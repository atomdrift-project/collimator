//! The document store: every file of a mirror parsed once.
//!
//! Extraction used to decompress and parse a file's report each time a row holding
//! the file was extracted: about seven times a nightly for a labeled file, and once
//! more for every archive that lists it. [`build`] reads a mirror (collimator.mirror)
//! once and keeps each file's [`FileDocument`]: scan's own summary of the file, with
//! every optional input gathered, so any route reads it. Extraction then takes a
//! row's documents from the store and never sees a report.
//!
//! Two files, both memory-mapped by readers:
//!
//! ```text
//! documents.bin   one record per file, in id order: zstd(postcard(FileDocument)).
//!                 An empty record is a file whose report is not read (an older
//!                 stored generation, or one that does not decode).
//! index.bin       MAGIC, u64 files, u64 symbols (0/1), u64 probe length, the probe
//!                 record padded to 8 bytes, files x u64 id (ascending),
//!                 (files + 1) x u64 offset into documents.bin. Little-endian.
//! ```
//!
//! A record's bytes follow the fields of scan's summary, so only the build that
//! wrote a store reads it. The probe is a known file's record: a reader that does
//! not decode it to the document it builds itself refuses the store. The probe's
//! report is of an older generation, so a store whose build read fewer of those
//! (left more files unread) is refused too.

use std::fs::{self, File};
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail, ensure};
use memmap2::Mmap;
use rayon::prelude::*;
use rusqlite::{Connection, OpenFlags};
use scan::features::{FileDocument, RawNeeds};

use crate::stored::{Placement, stored_file};

const MAGIC: &[u8; 8] = b"CDOCS\x01\0\0";
const RECORDS: &str = "documents.bin";
const INDEX: &str = "index.bin";
/// Files per build task: small enough that tasks balance across threads.
const TASK_FILES: usize = 20_000;
/// Upper bound on one decompressed report, as collimator's `MAX_REPORT_BYTES` bounds it.
const MAX_REPORT_BYTES: usize = 1 << 30;
/// Upper bound on one decompressed document.
const MAX_DOCUMENT_BYTES: usize = 1 << 30;
/// Speed over ratio: records are read far more often than they are written.
const ZSTD_LEVEL: i32 = 1;

/// The inputs a store's documents gather.
const fn needs(symbols: bool) -> RawNeeds {
    if symbols {
        RawNeeds::all()
    } else {
        RawNeeds::all().without_symbols()
    }
}

/// The placement of a file on its own: a document keeps none.
fn alone<'a>(file_type: &'a str, sha: &'a str, size: u64) -> Placement<'a> {
    Placement {
        id: 0,
        depth: 0,
        parent: None,
        path: "",
        file_type,
        sha,
        size,
    }
}

/// The document of a file by its stored report (decompressed; empty for none).
///
/// # Errors
///
/// When the report is not read: see [`stored_file`].
pub fn document(
    json: &[u8],
    file_type: &str,
    sha: &str,
    size: u64,
    needs: RawNeeds,
) -> Result<FileDocument> {
    let file = stored_file(json, &alone(file_type, sha, size))?;
    Ok(FileDocument::from_compact_file(&file, needs))
}

fn encode(doc: &FileDocument) -> Result<Vec<u8>> {
    let raw = postcard::to_stdvec(doc).context("document does not serialize")?;
    Ok(zstd::bulk::compress(&raw, ZSTD_LEVEL)?)
}

fn decode(record: &[u8]) -> Result<FileDocument> {
    let raw = crate::stored::decompress(record, MAX_DOCUMENT_BYTES)?;
    postcard::from_bytes(&raw).context("document is not this build's")
}

/// A known file, whose record tells a reader whether a store is its own build's.
fn probe(needs: RawNeeds) -> Result<FileDocument> {
    // v5 findings and facts with v7 context windows: every rewrite crate::older makes.
    let json = br#"{"f":"H\u2082O","x":3,"ts":[
        {"i":"objectives/exec/shell::probe","d":"runs a probe shell","l":3,"c":0.9,"a":"T1059","m":"E1059"},
        {"i":"micro/net/http::probe","d":"fetches a probe","l":2,"c":0.7}],
        "ff":{"m":{"file":{"size":64.0}},"i":["probe",["libc.so.6","system"]],"x":["e"],"fn":[["f",1]],"ct":["t"],"mc":["m"]},
        "ctx":[{"a":0,"b":"nm=QN","l":1},{"a":5,"t":"curl probe","l":2}]}"#;
    document(json, "shell", "ab", 64, needs)
}

fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(2 * bytes.len());
    for byte in bytes {
        out.push(char::from(DIGITS[usize::from(byte >> 4)]));
        out.push(char::from(DIGITS[usize::from(byte & 15)]));
    }
    out
}

fn open_mirror(mirror: &Path) -> Result<Connection> {
    let uri = format!("file:{}?immutable=1", mirror.display());
    let conn = Connection::open_with_flags(
        uri,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_URI,
    )
    .with_context(|| format!("opening {}", mirror.display()))?;
    conn.pragma_update(None, "mmap_size", 1_i64 << 40)?;
    Ok(conn)
}

/// One task's records on disk, and where each ends.
struct Shard {
    path: PathBuf,
    ids: Vec<u64>,
    lengths: Vec<u32>,
    unread: u64,
}

/// Parse the files with ids in `(low, high]` into one shard file.
fn build_shard(mirror: &Path, path: PathBuf, low: u64, high: u64, needs: RawNeeds) -> Result<Shard> {
    let conn = open_mirror(mirror)?;
    let mut rows = conn.prepare(
        "SELECT s.id, s.sha256, s.file_type, s.size_bytes, v.detail FROM samples s \
         LEFT JOIN verdicts v ON v.sample_id = s.id AND v.scanner_id = 1 \
         WHERE s.id > ?1 AND s.id <= ?2 ORDER BY s.id",
    )?;
    let mut output = BufWriter::with_capacity(1 << 20, File::create(&path)?);
    let mut shard = Shard {
        path,
        ids: Vec::new(),
        lengths: Vec::new(),
        unread: 0,
    };
    let mut found = rows.query((low.cast_signed(), high.cast_signed()))?;
    while let Some(row) = found.next()? {
        let id: i64 = row.get(0)?;
        let sha = hex(row.get_ref(1)?.as_blob()?);
        let file_type: Option<String> = row.get(2)?;
        let size: Option<i64> = row.get(3)?;
        let detail = row.get_ref(4)?.as_blob_or_null()?.unwrap_or_default();
        let read = if detail.is_empty() {
            Ok(Vec::new())
        } else {
            crate::stored::decompress(detail, MAX_REPORT_BYTES).map_err(anyhow::Error::from)
        }
        .and_then(|json| {
            document(
                &json,
                file_type.as_deref().unwrap_or(""),
                &sha,
                u64::try_from(size.unwrap_or(0)).unwrap_or(0),
                needs,
            )
        });
        let record = if let Ok(doc) = read {
            encode(&doc)?
        } else {
            shard.unread += 1;
            Vec::new()
        };
        output.write_all(&record)?;
        shard.ids.push(u64::try_from(id).context("negative sample id")?);
        shard.lengths.push(u32::try_from(record.len()).context("document over 4 GiB")?);
    }
    output.flush()?;
    Ok(shard)
}

/// What [`build`] wrote.
pub struct Built {
    pub files: u64,
    pub unread: u64,
    pub bytes: u64,
}

/// Parse every file of `mirror` once into a store at `out`, on `threads` threads.
///
/// # Errors
///
/// When the mirror cannot be read or the store cannot be written.
pub fn build(mirror: &Path, out: &Path, symbols: bool, threads: usize) -> Result<Built> {
    let needs = needs(symbols);
    let shards_dir = out.join("shards");
    fs::create_dir_all(&shards_dir)?;
    // Ids from the sha256 index, which is narrow and contiguous; cut into even tasks.
    let mut ids: Vec<u64> = Vec::new();
    {
        let conn = open_mirror(mirror)?;
        let mut all = conn.prepare("SELECT id FROM samples")?;
        let mut found = all.query(())?;
        while let Some(row) = found.next()? {
            ids.push(u64::try_from(row.get::<_, i64>(0)?).context("negative sample id")?);
        }
    }
    ids.sort_unstable();
    let mut bounds: Vec<u64> = vec![0];
    bounds.extend(ids.chunks(TASK_FILES).filter_map(<[u64]>::last));
    drop(ids);
    let tasks: Vec<(usize, u64, u64)> = bounds
        .windows(2)
        .enumerate()
        .map(|(index, pair)| (index, pair[0], pair[1]))
        .collect();
    let pool = rayon::ThreadPoolBuilder::new().num_threads(threads).build()?;
    let shards: Vec<Shard> = pool.install(|| {
        tasks
            .par_iter()
            .map(|&(index, low, high)| {
                let path = shards_dir.join(format!("{index:06}.bin"));
                build_shard(mirror, path, low, high, needs)
                    .with_context(|| format!("files with ids in ({low}, {high}]"))
            })
            .collect::<Result<_>>()
    })?;

    // Shards are in id order: appended as they are, they are the store.
    let mut records = File::create(out.join(RECORDS))?;
    let mut built = Built {
        files: 0,
        unread: 0,
        bytes: 0,
    };
    let mut offsets: Vec<u64> = vec![0];
    for shard in &shards {
        io::copy(&mut File::open(&shard.path)?, &mut records)?;
        fs::remove_file(&shard.path)?;
        for length in &shard.lengths {
            built.bytes += u64::from(*length);
            offsets.push(built.bytes);
        }
        built.files += shard.ids.len() as u64;
        built.unread += shard.unread;
    }
    records.sync_all()?;
    fs::remove_dir(&shards_dir)?;

    let probe = encode(&probe(needs)?)?;
    let mut index = BufWriter::with_capacity(1 << 20, File::create(out.join(INDEX))?);
    index.write_all(MAGIC)?;
    index.write_all(&built.files.to_le_bytes())?;
    index.write_all(&u64::from(symbols).to_le_bytes())?;
    index.write_all(&(probe.len() as u64).to_le_bytes())?;
    index.write_all(&probe)?;
    index.write_all(&vec![0u8; probe.len().next_multiple_of(8) - probe.len()])?;
    for id in shards.iter().flat_map(|shard| &shard.ids) {
        index.write_all(&id.to_le_bytes())?;
    }
    for offset in &offsets {
        index.write_all(&offset.to_le_bytes())?;
    }
    index.into_inner().map_err(io::IntoInnerError::into_error)?.sync_all()?;
    Ok(built)
}

/// What a store holds for a file.
pub enum Held {
    /// The file's document.
    Document(Box<FileDocument>),
    /// The file's report is not read: the row is extracted another way.
    Unread,
    /// No such file: hopper lists it and holds nothing for it.
    Absent,
}

/// A store, open for reading.
pub struct Store {
    records: Mmap,
    index: Mmap,
    files: usize,
    /// Byte offset of the ids in `index`; the offsets follow them.
    ids_at: usize,
    needs: RawNeeds,
}

fn word(bytes: &[u8], at: usize) -> u64 {
    let mut word = [0u8; 8];
    word.copy_from_slice(&bytes[at..at + 8]);
    u64::from_le_bytes(word)
}

impl Store {
    /// Open the store at `dir`.
    ///
    /// # Errors
    ///
    /// When it is not a store, or not one this build wrote.
    pub fn open(dir: &Path) -> Result<Self> {
        let map = |name: &str| -> Result<Mmap> {
            let file = File::open(dir.join(name)).with_context(|| format!("opening {name} in {}", dir.display()))?;
            // SAFETY: a store is written once, then renamed into place; nothing truncates it.
            Ok(unsafe { Mmap::map(&file)? })
        };
        let (records, index) = (map(RECORDS)?, map(INDEX)?);
        ensure!(index.len() >= 32 && &index[..8] == MAGIC, "{} is not a document store", dir.display());
        let files = usize::try_from(word(&index, 8))?;
        let needs = needs(word(&index, 16) == 1);
        let probe_len = usize::try_from(word(&index, 24))?;
        let ids_at = 32 + probe_len.next_multiple_of(8);
        ensure!(index.len() == ids_at + 8 * (2 * files + 1), "{} is truncated", dir.display());
        let own = decode(&index[32..32 + probe_len]).ok();
        ensure!(
            own.as_ref() == Some(&probe(needs)?),
            "{} was written by another build of this program: build the documents again",
            dir.display()
        );
        let store = Self {
            records,
            index,
            files,
            ids_at,
            needs,
        };
        ensure!(
            usize::try_from(store.offset(files))? == store.records.len(),
            "{} does not match its index",
            dir.display()
        );
        Ok(store)
    }

    /// The inputs this store's documents gather.
    pub const fn needs(&self) -> RawNeeds {
        self.needs
    }

    fn id(&self, at: usize) -> u64 {
        word(&self.index, self.ids_at + 8 * at)
    }

    fn offset(&self, at: usize) -> u64 {
        word(&self.index, self.ids_at + 8 * (self.files + at))
    }

    /// The document of the file with sample id `sample`.
    ///
    /// # Errors
    ///
    /// When its record does not decode.
    pub fn get(&self, sample: u64) -> Result<Held> {
        let (mut low, mut high) = (0, self.files);
        while low < high {
            let middle = low + (high - low) / 2;
            if self.id(middle) < sample {
                low = middle + 1;
            } else {
                high = middle;
            }
        }
        if low == self.files || self.id(low) != sample {
            return Ok(Held::Absent);
        }
        let (start, end) = (usize::try_from(self.offset(low))?, usize::try_from(self.offset(low + 1))?);
        if start == end {
            return Ok(Held::Unread);
        }
        let Some(record) = self.records.get(start..end) else {
            bail!("document {sample} lies outside the store");
        };
        Ok(Held::Document(Box::new(decode(record).with_context(|| format!("document {sample}"))?)))
    }
}
