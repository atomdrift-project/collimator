//! Training-time feature extraction: scan's serving extractor, run over rows as
//! hopper stores them, so a model is trained on the features it is served.
//!
//! `collimator-extract-rows SPEC...` reads batches on stdin and answers each on stdout, so a
//! training worker only runs SQL: it passes each file's placement and its stored
//! report (zstd-compressed JSON, as hopper keeps it) and gets sparse feature rows.
//! With several specs a row is decoded and parsed once, with every input any of them
//! reads, and projected into each (as serving scores one parse on many routes).
//!
//! `collimator-extract-rows build-documents MIRROR DIR [--symbols] [--threads N]` parses
//! every file of a mirror once into a document store (see `documents.rs`), and
//! `collimator-extract-rows --version` prints scan's feature ABI and spec version as JSON.
//! `collimator-extract-rows check-documents DIR` exits 0 when this build reads the store,
//! and `collimator-extract-rows --documents DIR SPEC...` extracts from it: a request then
//! carries each file's sample id (u64) where its report would be, and no report is read.
//! `collimator-extract-rows --documents DIR --count-keywords SOURCE...` counts keyword
//! document frequencies instead: the same requests, and per batch one answer, the number
//! of its rows each word of each source (`ruleword`, `descword`, ...) appears in, from the
//! words each document already holds. No report is decoded or walked again.
//! All integers little-endian.
//!
//! Request:  u32 rows (0 ends the process), then per row:
//!             u8 member (1: graded alone, as an archive member), u32 files, then per file:
//!             u32 id, u32 depth, u32 parent (`u32::MAX`: none), u64 size,
//!             u32+bytes path, u32+bytes type, u32+bytes sha, u32+bytes report (empty: none;
//!             with --documents, the file's sample id as u64)
//! Response: per row, per spec in argument order:
//!           i32 nnz, i64 risk of the first file, nnz x u32 column, nnz x f32 value.
//!           nnz -1 marks a row this does not read (an older stored generation, a
//!           report that does not decode, or a document that is not its file's); the
//!           caller extracts it the way it always has.
//!           With `COLLIMATOR_EXTRACT_EXPLAIN=1` the reason goes to stderr, one line per row.
//! Response with --count-keywords, per batch: u32 unread rows, their u32 indices in the
//!           batch (the caller counts those itself); u32 rows read with a blank description;
//!           then per source in argument order: u32 words, each u32+bytes word, u32 rows.

use std::collections::{HashMap, HashSet};
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::path::Path;

use anyhow::{Context, Result, bail, ensure};
use scan::features::{ExtractContext, FeatureSpec, FileDocument, KeywordSource, ParsedReport, RawNeeds};

mod documents;
mod older;
mod stored;
use documents::{Held, Store};
use stored::{Placement, stored_file};

/// Upper bound on one decompressed report, as collimator's `MAX_REPORT_BYTES` bounds it.
const MAX_REPORT_BYTES: usize = 1 << 30;

struct File {
    id: u32,
    depth: u32,
    parent: Option<u32>,
    size: u64,
    path: String,
    kind: String,
    sha: String,
    report: Vec<u8>,
}

fn read_u8(input: &mut impl Read) -> io::Result<u8> {
    let mut b = [0u8; 1];
    input.read_exact(&mut b)?;
    Ok(b[0])
}

fn read_u32(input: &mut impl Read) -> io::Result<u32> {
    let mut b = [0u8; 4];
    input.read_exact(&mut b)?;
    Ok(u32::from_le_bytes(b))
}

fn read_u64(input: &mut impl Read) -> io::Result<u64> {
    let mut b = [0u8; 8];
    input.read_exact(&mut b)?;
    Ok(u64::from_le_bytes(b))
}

fn read_bytes(input: &mut impl Read) -> io::Result<Vec<u8>> {
    let len = read_u32(input)? as usize;
    let mut bytes = vec![0u8; len];
    input.read_exact(&mut bytes)?;
    Ok(bytes)
}

fn read_string(input: &mut impl Read) -> Result<String> {
    String::from_utf8(read_bytes(input)?).context("non-UTF-8 placement field")
}

/// A requested row: whether it is a member graded alone, and its files.
type Row = (bool, Vec<File>);

fn read_row(input: &mut impl Read) -> Result<Row> {
    let member = read_u8(input)? == 1;
    let count = read_u32(input)?;
    let mut files = Vec::with_capacity(count as usize);
    for _ in 0..count {
        let id = read_u32(input)?;
        let depth = read_u32(input)?;
        let parent = read_u32(input)?;
        let size = read_u64(input)?;
        files.push(File {
            id,
            depth,
            parent: (parent != u32::MAX).then_some(parent),
            size,
            path: read_string(input)?,
            kind: read_string(input)?,
            sha: read_string(input)?,
            report: read_bytes(input)?,
        });
    }
    Ok((member, files))
}

/// A row's files as compact files, or why one of them is not read.
fn compact_files(files: &[File]) -> Result<Vec<cleave::types::CompactFile>> {
    let mut compact = Vec::with_capacity(files.len());
    for file in files {
        let json = if file.report.is_empty() {
            Vec::new()
        } else {
            stored::decompress(&file.report, MAX_REPORT_BYTES)
                .with_context(|| format!("file {} ({}) does not decompress", file.id, file.kind))?
        };
        let place = Placement {
            id: file.id,
            depth: file.depth,
            parent: file.parent,
            path: &file.path,
            file_type: &file.kind,
            sha: &file.sha,
            size: file.size,
        };
        compact.push(
            stored_file(&json, &place)
                .with_context(|| format!("file {} ({}) at depth {}", file.id, file.kind, file.depth))?,
        );
    }
    Ok(compact)
}

/// A row parsed from its stored reports, and its first file's risk.
fn parse_reports(needs: RawNeeds, member: bool, files: &[File]) -> Result<(ParsedReport, i64)> {
    let compact = compact_files(files)?;
    let Some(first) = compact.first() else {
        bail!("row has no files");
    };
    let parsed = if member {
        // Graded on its own, as an archive member: formula and risk are the file's.
        ParsedReport::from_compact_file(first, needs)
    } else {
        ParsedReport::from_compact_files(&compact.iter().collect::<Vec<_>>(), needs)
    };
    Ok((parsed, first.risk))
}

/// The documents of `files`, each with where it sits, or why one is not read.
fn row_documents<'a>(
    store: &Store,
    files: &'a [File],
) -> Result<Vec<(FileDocument, scan::features::Placement<'a>)>> {
    let mut placed = Vec::with_capacity(files.len());
    for file in files {
        let sample = <[u8; 8]>::try_from(file.report.as_slice())
            .map(u64::from_le_bytes)
            .ok()
            .with_context(|| format!("file {} carries no sample id", file.id))?;
        let doc = match store.get(sample)? {
            Held::Document(doc) => {
                // A document is its file's type and size as the mirror held them.
                #[expect(clippy::cast_precision_loss, reason = "as the summary narrows it")]
                let same = doc.file_type() == file.kind
                    && doc.size_bytes().to_bits() == (file.size as f64).to_bits();
                ensure!(same, "file {} ({}): document {sample} is of another file", file.id, file.kind);
                *doc
            }
            Held::Unread => bail!(
                "file {} ({}) at depth {}: its report is not read",
                file.id,
                file.kind,
                file.depth
            ),
            // Listed with nothing held for it: its placement alone, as an empty report reads.
            Held::Absent => documents::document(b"", &file.kind, &file.sha, file.size, store.needs())?,
        };
        let place = scan::features::Placement {
            id: file.id,
            parent: file.parent,
            depth: file.depth,
            path: &file.path,
        };
        placed.push((doc, place));
    }
    Ok(placed)
}

/// A row put together from its files' documents, and its first file's risk.
fn parse_documents(store: &Store, member: bool, files: &[File]) -> Result<(ParsedReport, i64)> {
    // A member is graded on its own: only the first file is read.
    let read = if member { files.len().min(1) } else { files.len() };
    let mut placed = row_documents(store, &files[..read])?;
    let Some((first, _)) = placed.first() else {
        bail!("row has no files");
    };
    let risk = first.risk();
    let parsed = if member {
        let (doc, place) = placed.swap_remove(0);
        ParsedReport::from_member_document(doc, &place)
    } else {
        ParsedReport::from_documents(placed)
    };
    Ok((parsed, risk))
}

/// A row parsed once for every spec: its features under each, and its first file's
/// risk, or why this does not read it.
fn extract(
    contexts: &[ExtractContext],
    needs: RawNeeds,
    store: Option<&Store>,
    member: bool,
    files: &[File],
) -> Result<(Vec<Vec<f32>>, i64)> {
    let (parsed, risk) = match store {
        Some(store) => parse_documents(store, member, files)?,
        None => parse_reports(needs, member, files)?,
    };
    let features = contexts.iter().map(|ctx| ctx.extract_from_parsed(&parsed)).collect();
    Ok((features, risk))
}

/// Per source, the rows of `batch` each word appears in (once per row, however many of
/// its files hold it), the indices of rows not read, and how many rows read have a
/// blank description, which only description sources count.
fn count_batch_keywords(
    store: &Store,
    sources: &[KeywordSource],
    batch: &[Row],
) -> (Vec<HashMap<String, u32>>, Vec<u32>, u32) {
    let describes = sources
        .iter()
        .any(|s| matches!(s, KeywordSource::Description | KeywordSource::IdAndDescription));
    let mut counts = vec![HashMap::<String, u32>::new(); sources.len()];
    let mut unread = Vec::new();
    let mut missing = 0;
    for (index, (_member, files)) in batch.iter().enumerate() {
        // Every file of the row is read, member or not: a report's words are its files'.
        let Ok(placed) = row_documents(store, files) else {
            unread.push(u32::try_from(index).unwrap_or(u32::MAX));
            continue;
        };
        let mut misses = false;
        let mut words = vec![HashSet::<&str>::new(); sources.len()];
        for (doc, _) in &placed {
            misses |= doc.keywords().misses_description();
            for (seen, source) in words.iter_mut().zip(sources) {
                seen.extend(doc.keywords().words(*source));
            }
        }
        missing += u32::from(describes && misses);
        for (count, seen) in counts.iter_mut().zip(words) {
            for word in seen {
                match count.get_mut(word) {
                    Some(n) => *n += 1,
                    None => {
                        count.insert(word.to_owned(), 1);
                    }
                }
            }
        }
    }
    (counts, unread, missing)
}

fn write_string(output: &mut impl Write, value: &str) -> io::Result<()> {
    output.write_all(&u32::try_from(value.len()).unwrap_or(u32::MAX).to_le_bytes())?;
    output.write_all(value.as_bytes())
}

/// `--count-keywords SOURCE...`: answer each batch with its keyword document frequencies.
fn count_keywords(store: &Store, names: &[String]) -> Result<()> {
    let sources = names
        .iter()
        .map(|name| {
            KeywordSource::ALL
                .into_iter()
                .find(|source| source.name() == name)
                .with_context(|| format!("unknown keyword source {name}"))
        })
        .collect::<Result<Vec<_>>>()?;
    let mut input = BufReader::with_capacity(1 << 20, io::stdin());
    let mut output = BufWriter::with_capacity(1 << 20, io::stdout());
    while let Some(batch) = read_batch(&mut input)? {
        let (counts, unread, missing) = count_batch_keywords(store, &sources, &batch);
        output.write_all(&u32::try_from(unread.len()).unwrap_or(u32::MAX).to_le_bytes())?;
        for index in &unread {
            output.write_all(&index.to_le_bytes())?;
        }
        output.write_all(&missing.to_le_bytes())?;
        for count in &counts {
            output.write_all(&u32::try_from(count.len()).unwrap_or(u32::MAX).to_le_bytes())?;
            for (word, rows) in count {
                write_string(&mut output, word)?;
                output.write_all(&rows.to_le_bytes())?;
            }
        }
        output.flush()?;
    }
    Ok(())
}

/// The next batch of rows, or None when the caller is done.
fn read_batch(input: &mut impl Read) -> Result<Option<Vec<Row>>> {
    let rows = match read_u32(input) {
        Ok(0) => return Ok(None),
        Ok(rows) => rows,
        Err(err) if err.kind() == io::ErrorKind::UnexpectedEof => return Ok(None),
        Err(err) => return Err(err.into()),
    };
    // The whole batch is read before any answer is written, so a caller that
    // writes a batch and then reads its answers can never deadlock on full pipes.
    let mut batch = Vec::with_capacity(rows as usize);
    for _ in 0..rows {
        batch.push(read_row(input)?);
    }
    Ok(Some(batch))
}

/// `build-documents MIRROR DIR [--symbols] [--threads N]`: answer with what was written.
fn build_documents(arguments: &[String]) -> Result<()> {
    let mut paths = Vec::new();
    let mut symbols = false;
    let mut threads = std::thread::available_parallelism().map_or(1, std::num::NonZero::get);
    let mut rest = arguments.iter();
    while let Some(argument) = rest.next() {
        match argument.as_str() {
            "--symbols" => symbols = true,
            "--threads" => {
                threads = rest.next().context("--threads needs a number")?.parse()?;
            }
            path => paths.push(path),
        }
    }
    let [mirror, out] = paths.as_slice() else {
        bail!("usage: collimator-extract-rows build-documents MIRROR DIR [--symbols] [--threads N]");
    };
    let built = documents::build(Path::new(mirror), Path::new(out), symbols, threads)?;
    println!(
        r#"{{"files": {}, "unread": {}, "bytes": {}, "symbols": {symbols}}}"#,
        built.files, built.unread, built.bytes
    );
    Ok(())
}

fn write_row(output: &mut impl Write, row: Option<(&[f32], i64)>) -> io::Result<()> {
    let Some((features, risk)) = row else {
        output.write_all(&(-1i32).to_le_bytes())?;
        return output.write_all(&0i64.to_le_bytes());
    };
    let nonzero: Vec<(u32, f32)> = features
        .iter()
        .enumerate()
        .filter(|(_, value)| **value != 0.0)
        .map(|(column, value)| (u32::try_from(column).unwrap_or(u32::MAX), *value))
        .collect();
    let count = i32::try_from(nonzero.len()).unwrap_or(i32::MAX);
    output.write_all(&count.to_le_bytes())?;
    output.write_all(&risk.to_le_bytes())?;
    for (column, _) in &nonzero {
        output.write_all(&column.to_le_bytes())?;
    }
    for (_, value) in &nonzero {
        output.write_all(&value.to_le_bytes())?;
    }
    Ok(())
}

fn main() -> Result<()> {
    let mut specs: Vec<String> = std::env::args().skip(1).collect();
    if specs.first().is_some_and(|first| first == "build-documents") {
        return build_documents(&specs[1..]);
    }
    if specs.first().is_some_and(|first| first == "--version") {
        // What the rows it extracts depend on (collimator keys its feature caches on this),
        // and the modes beyond extraction this build has, so a caller can tell an older build.
        println!(
            "{{\"model_abi\": {}, \"spec_version\": {}, \"count_keywords\": true}}",
            scan::features::EXPECTED_MODEL_ABI_VERSION,
            scan::features::EXPECTED_SPEC_VERSION
        );
        return Ok(());
    }
    if specs.first().is_some_and(|first| first == "check-documents") {
        let [_, dir] = specs.as_slice() else {
            bail!("usage: collimator-extract-rows check-documents DIR");
        };
        Store::open(Path::new(dir))?;
        return Ok(());
    }
    let store = if specs.first().is_some_and(|first| first == "--documents") && specs.len() > 1 {
        let dir = specs.remove(1);
        specs.remove(0);
        Some(Store::open(Path::new(&dir))?)
    } else {
        None
    };
    if specs.first().is_some_and(|first| first == "--count-keywords") {
        let Some(store) = &store else {
            bail!("--count-keywords reads a document store: give --documents DIR first");
        };
        return count_keywords(store, &specs[1..]);
    }
    if specs.is_empty() {
        bail!("usage: collimator-extract-rows [--documents DIR] SPEC... < requests > responses");
    }
    let contexts = specs
        .iter()
        .map(|spec| {
            FeatureSpec::load(Path::new(spec))
                .map(|spec| ExtractContext::new(&spec))
                .with_context(|| format!("loading {spec}"))
        })
        .collect::<Result<Vec<_>>>()?;
    let needs = contexts
        .iter()
        .fold(RawNeeds::default(), |needs, ctx| needs.union(ctx.raw_needs()));
    if let Some(store) = &store {
        ensure!(
            store.needs().union(needs) == store.needs(),
            "the documents hold no symbols, which a spec reads: build them with --symbols"
        );
    }
    let explain = std::env::var_os("COLLIMATOR_EXTRACT_EXPLAIN").is_some_and(|v| v == "1");
    let mut input = BufReader::with_capacity(1 << 20, io::stdin());
    let mut output = BufWriter::with_capacity(1 << 20, io::stdout());
    while let Some(batch) = read_batch(&mut input)? {
        for (member, files) in &batch {
            let row = extract(&contexts, needs, store.as_ref(), *member, files);
            if explain && let Err(err) = &row {
                eprintln!("collimator-extract-rows: not read: {err:#}");
            }
            match &row {
                Ok((features, risk)) => {
                    for vector in features {
                        write_row(&mut output, Some((vector, *risk)))?;
                    }
                }
                Err(_) => {
                    for _ in &contexts {
                        write_row(&mut output, None)?;
                    }
                }
            }
        }
        output.flush()?;
    }
    Ok(())
}
