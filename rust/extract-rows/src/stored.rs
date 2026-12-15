//! Reports as hopper stores them, read for training-time feature extraction.
//!
//! Hopper keeps one report per file and moves what says where the file sat
//! (id, path, type, sha, size, depth, parent) out of it, into its own tables;
//! training puts a sample's files back together from those. This reads one such
//! stored report into a [`CompactFile`] with its placement restored, so training
//! can extract with the same code that scores at serving time.
//!
//! Older stored generations (v4-v7) spell their keys differently (`ts`, `ff`,
//! `find`, `fact`, `x`, `f`, …); [`crate::older`] rewrites them as the current
//! one the way collimator's Python walk reads them. One it cannot map returns
//! [`StoredError::OlderGeneration`], and the caller extracts the row in Python.

use std::io::{self, Read};

use cleave::types::CompactFile;
use serde_json::{Map, Value};

/// Decompress one zstd report of at most `max` bytes into a buffer of its own size.
///
/// A buffer of `max` bytes for every file mapped and unmapped a gigabyte each time:
/// many threads at once queued on the kernel's mapping lock and sat idle.
///
/// # Errors
///
/// When the data does not decompress, or holds more than `max` bytes.
pub fn decompress(src: &[u8], max: usize) -> io::Result<Vec<u8>> {
    if let Ok(Some(size)) = zstd::zstd_safe::get_frame_content_size(src)
        && let Ok(size) = usize::try_from(size)
        && size <= max
        && let Ok(out) = zstd::bulk::decompress(src, size)
    {
        return Ok(out);
    }
    // No size in the header (or more than one frame): read it as a stream, bounded.
    let mut out = Vec::new();
    zstd::stream::read::Decoder::new(src)?
        .take(max as u64 + 1)
        .read_to_end(&mut out)?;
    if out.len() > max {
        return Err(io::Error::other(format!("decompresses to over {max} bytes")));
    }
    Ok(out)
}

/// Keys that only an older stored generation uses (v4-v7). A v8 report never has them.
const OLDER_GENERATION_KEYS: &[&str] = &[
    "ts", "fs", "ff", "find", "fact", "x", "f", "is", "sz", "dp", "p", "ms", "ss",
];

/// Where a stored file sat in its sample: what hopper keeps outside the report.
#[derive(Debug, Clone, Copy)]
pub struct Placement<'a> {
    /// The file's index in the sample's `files`.
    pub id: u32,
    /// Archive nesting depth; 0 for the sample itself.
    pub depth: u32,
    /// The containing file's id, for a file inside another.
    pub parent: Option<u32>,
    /// Display path, members joined with `!!`.
    pub path: &'a str,
    /// Detected file type.
    pub file_type: &'a str,
    /// Hex sha256.
    pub sha: &'a str,
    /// Size in bytes.
    pub size: u64,
}

/// Why a stored report was not read.
#[derive(Debug)]
pub enum StoredError {
    /// The report is of an older stored generation; extract it another way.
    OlderGeneration(String),
    /// The report is not a JSON object.
    NotAnObject,
    /// The report did not parse as the current generation.
    Invalid(serde_json::Error),
}

impl std::fmt::Display for StoredError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::OlderGeneration(why) => write!(f, "older stored report generation: {why}"),
            Self::NotAnObject => f.write_str("stored report is not a JSON object"),
            Self::Invalid(err) => write!(f, "stored report is not v8: {err}"),
        }
    }
}

impl std::error::Error for StoredError {}

/// Read one stored per-file report (decompressed JSON; empty for a file with no
/// report, which is listed by its placement alone) with its placement restored.
///
/// Composite findings name their source files by sha in storage, where a compact
/// report names them by index. No feature reads them, so sources without an index
/// are dropped rather than resolved.
///
/// # Errors
///
/// [`StoredError::OlderGeneration`] for a pre-v8 report, otherwise when the JSON
/// is not an object or does not parse as a v8 file.
pub fn stored_file(json: &[u8], place: &Placement<'_>) -> Result<CompactFile, StoredError> {
    let mut object = if json.iter().all(u8::is_ascii_whitespace) {
        Map::new()
    } else {
        match serde_json::from_slice::<Value>(json).map_err(StoredError::Invalid)? {
            Value::Object(object) => object,
            _ => return Err(StoredError::NotAnObject),
        }
    };
    let older = OLDER_GENERATION_KEYS
        .iter()
        .any(|key| object.contains_key(*key));
    if older && let Err(why) = crate::older::to_current(&mut object) {
        return Err(StoredError::OlderGeneration(why.into()));
    }
    if let Some(Value::Array(traits)) = object.get_mut("traits") {
        for finding in traits.iter_mut() {
            if let Some(Value::Array(sources)) = finding.get_mut("from") {
                sources.retain(|source| source.get("file").is_some());
            }
        }
    }
    object.insert("id".into(), place.id.into());
    object.insert("depth".into(), place.depth.into());
    object.insert("path".into(), place.path.into());
    object.insert("type".into(), place.file_type.into());
    object.insert("sha".into(), place.sha.into());
    object.insert("size".into(), place.size.into());
    match place.parent {
        Some(parent) => object.insert("pid".into(), parent.into()),
        None => object.remove("pid"),
    };
    serde_json::from_value(Value::Object(object)).map_err(|error| {
        // A rewritten report that still does not read as current: leave it to Python.
        if older {
            StoredError::OlderGeneration(format!("rewritten, it does not read: {error}"))
        } else {
            StoredError::Invalid(error)
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn place(id: u32, depth: u32, parent: Option<u32>) -> Placement<'static> {
        Placement {
            id,
            depth,
            parent,
            path: "a.zip!!b.js",
            file_type: "javascript",
            sha: "ab",
            size: 7,
        }
    }

    #[test]
    fn restores_placement_and_drops_unplaced_sources() {
        let json = br#"{"mol":"Md","risk":2,"traits":[{"id":"x/y::z","crit":3,"conf":0.9,
            "from":[{"sha256":"cd"},{"file":0}]}]}"#;
        let file = stored_file(json, &place(1, 1, Some(0))).expect("v8 report");
        assert_eq!(
            (file.id, file.depth, file.parent, file.size),
            (1, 1, Some(0), 7)
        );
        assert_eq!(
            (
                file.path.as_str(),
                file.file_type.as_str(),
                file.sha.as_str()
            ),
            ("a.zip!!b.js", "javascript", "ab")
        );
        assert_eq!((file.formula.as_deref(), file.risk), (Some("Md"), 2));
    }

    #[test]
    fn a_file_without_a_report_is_its_placement() {
        let file = stored_file(b"", &place(0, 0, None)).expect("empty report");
        assert_eq!((file.id, file.risk, file.formula.as_deref()), (0, 0, None));
    }

    #[test]
    fn older_generations_read_as_python_reads_them() {
        let file = stored_file(
            br#"{"ts":[{"i":"a/b::c","l":4,"c":0.9,"d":"x","a":"T1059","m":"E1","el":3}],"x":7,"f":"H",
                 "ff":{"m":{"file":{"size":3.0}},"i":["malloc",["k32.dll","CreateFileW",3]],"x":["e"],"fn":[["f",1]]},
                 "is":["ignored, ff.i wins"],"ss":[[0,"s"]],"k":{"a.b":1}}"#,
            &place(0, 0, None),
        )
        .expect("v5 report");
        assert_eq!((file.risk, file.formula.as_deref()), (7, Some("H")));
        let finding = &file.findings[0];
        assert_eq!((finding.id.as_str(), finding.criticality, finding.attack.as_deref()), ("a/b::c", 4, Some("T1059")));
        let imports: Vec<_> = file.facts.imports.iter().map(|i| (i.library.as_str(), i.name.as_str())).collect();
        assert_eq!(imports, [("", "malloc"), ("k32.dll", "CreateFileW")]);
        assert_eq!(file.facts.exports[0].name, "e");
        assert_eq!(file.facts.functions[0].name, "f");

        // v7 context windows: Z85 `b` kept, plain `t` as byte text.
        let file = stored_file(
            br#"{"find":[],"ctx":[{"a":3,"b":"nm=QN","l":1,"n":[]},{"a":9,"t":"hi\u0000\u00e9","l":2}]}"#,
            &place(0, 0, None),
        )
        .expect("v7 context");
        let windows: Vec<_> = file.context.iter().map(|w| (w.loc, w.data.clone())).collect();
        assert_eq!(windows, [(3, b"Hell".to_vec()), (9, b"hi\0\xc3\xa9".to_vec())]);

        // Facts empty: v4 `ms` and `is` stand in.
        let file = stored_file(br#"{"find":[],"fact":{},"ms":{"file":{"size":1.0}},"is":["a"]}"#, &place(0, 0, None))
            .expect("v4 metrics");
        assert!(file.facts.metrics.is_some());
        assert_eq!(file.facts.imports.len(), 1);
    }

    #[test]
    fn older_shapes_it_does_not_map_are_refused_not_guessed() {
        for json in [
            &br#"{"fs":[]}"#[..],
            br#"{"ts":{"not":"a list"}}"#,
            br#"{"ts":[],"ff":{"i":[{"n":"dict import"}]}}"#,
            br#"{"ts":[],"ff":{"ct":[1]}}"#,
            br#"{"ts":[],"ctx":[{"a":0,"b":"nm=QN","t":"both"}]}"#,
        ] {
            assert!(matches!(
                stored_file(json, &place(0, 0, None)),
                Err(StoredError::OlderGeneration(_))
            ));
        }
        assert!(matches!(
            stored_file(b"[1]", &place(0, 0, None)),
            Err(StoredError::NotAnObject)
        ));
    }
}
