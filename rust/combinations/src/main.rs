//! Exact document frequencies of the most frequent token pairs, triples or quadruples.
//!
//! Vocabulary discovery ranks combinations of a document's paths by how many
//! documents contain them, then keeps the top few thousand. Counting every
//! combination of every document is what made discovery slow (a malware PE
//! row alone yields about 150,000 triples), yet almost none of them can rank.
//! A combination occurs in no more documents than each of its parts (the
//! Apriori bound), so at a threshold T only combinations whose parts all reach
//! T need counting, and the counts of those that reach T are exact.
//!
//! This finds a threshold T (never below `minimum`) at which at least `rank`
//! combinations reach T, or uses `minimum` when fewer exist, and writes every
//! combination with count >= T. Any top-`rank` query over counts >= `minimum`
//! is then answered exactly by the output; a reader needing more lowers T.
//!
//! Input (stdin, little-endian):
//!   u32 order (2 to 4), u64 minimum, u64 rank,
//!   u32 tokens, then each token's u32 id, in the order its sets list it;
//!   u64 documents, then per document: u64 weight (identical documents it stands for),
//!   u32 sets, then per set: u32 length and that many token ids (in token order).
//! A document counts a combination once, whichever and however many of its sets hold it.
//!
//! Output (stdout, little-endian): u64 threshold, u64 combinations, then per
//! combination in ascending (id, id, ...) order: `order` big-endian u32 ids (the
//! counts table's packed key) and a u64 count.

use std::io::{self, BufWriter, Read, Write};
use std::sync::Mutex;
use std::time::Instant;

use rayon::prelude::*;
use rustc_hash::{FxHashMap, FxHashSet};

/// Dense token ids are packed up to four to a u128 key.
const ID_BITS: u32 = 21;
const ID_MASK: Key = (1 << ID_BITS) - 1;
const MAX_TOKENS: usize = 1 << ID_BITS;
const MAX_ORDER: usize = 4;

type Key = u128;
/// Lock shards of the global count map; a power of two.
const SHARD_BITS: u32 = 10;
/// Combinations a worker aggregates locally before handing them to the shards.
const LOCAL_KEYS: usize = 1 << 20;

type Error = Box<dyn std::error::Error + Send + Sync>;

/// Documents as flat arrays: each document is a run of sets, each set a run of ids.
struct Documents {
    weights: Vec<u64>,
    /// Per document, its first set; one extra entry ends the last.
    set_starts: Vec<usize>,
    /// Per set, its first id; one extra entry ends the last.
    id_starts: Vec<usize>,
    ids: Vec<u32>,
}

impl Documents {
    fn len(&self) -> usize {
        self.weights.len()
    }

    fn sets(&self, doc: usize) -> impl Iterator<Item = &[u32]> {
        (self.set_starts[doc]..self.set_starts[doc + 1])
            .map(|s| &self.ids[self.id_starts[s]..self.id_starts[s + 1]])
    }

    fn is_single(&self, doc: usize) -> bool {
        self.set_starts[doc + 1] - self.set_starts[doc] == 1
    }
}

struct Reader<'a> {
    data: &'a [u8],
    at: usize,
}

impl Reader<'_> {
    fn take<const N: usize>(&mut self) -> Result<[u8; N], Error> {
        let end = self.at + N;
        let bytes = self.data.get(self.at..end).ok_or("truncated input")?;
        self.at = end;
        Ok(bytes.try_into()?)
    }

    fn u32(&mut self) -> Result<u32, Error> {
        Ok(u32::from_le_bytes(self.take()?))
    }

    fn u64(&mut self) -> Result<u64, Error> {
        Ok(u64::from_le_bytes(self.take()?))
    }

    fn len(&mut self) -> Result<usize, Error> {
        Ok(usize::try_from(self.u32()?)?)
    }
}

struct Request {
    order: usize,
    minimum: u64,
    rank: usize,
    /// Dense id -> the caller's token id.
    tokens: Vec<u32>,
    documents: Documents,
}

fn read_request(data: &[u8]) -> Result<Request, Error> {
    let mut r = Reader { data, at: 0 };
    let order = r.len()?;
    if !(2..=MAX_ORDER).contains(&order) {
        return Err(format!("order {order} is not 2 to {MAX_ORDER}").into());
    }
    let minimum = r.u64()?.max(1);
    let rank = usize::try_from(r.u64()?)?;
    let count = r.len()?;
    if count > MAX_TOKENS {
        return Err(format!("{count} tokens exceed {MAX_TOKENS}").into());
    }
    let mut tokens = Vec::with_capacity(count);
    let mut dense: FxHashMap<u32, u32> = FxHashMap::default();
    for index in 0..count {
        let id = r.u32()?;
        if dense.insert(id, u32::try_from(index)?).is_some() {
            return Err(format!("token {id} listed twice").into());
        }
        tokens.push(id);
    }
    let n_docs = usize::try_from(r.u64()?)?;
    let mut documents = Documents {
        weights: Vec::with_capacity(n_docs),
        set_starts: vec![0],
        id_starts: vec![0],
        ids: Vec::new(),
    };
    for _ in 0..n_docs {
        documents.weights.push(r.u64()?);
        let sets = r.len()?;
        for _ in 0..sets {
            let length = r.len()?;
            let start = documents.ids.len();
            for _ in 0..length {
                let id = r.u32()?;
                let index = *dense
                    .get(&id)
                    .ok_or_else(|| format!("unknown token {id}"))?;
                documents.ids.push(index);
            }
            if !documents.ids[start..].windows(2).all(|w| w[0] < w[1]) {
                return Err("a set does not list its tokens once each, in token order".into());
            }
            documents.id_starts.push(documents.ids.len());
        }
        documents.set_starts.push(documents.id_starts.len() - 1);
    }
    if r.at != data.len() {
        return Err("trailing input".into());
    }
    Ok(Request {
        order,
        minimum,
        rank,
        tokens,
        documents,
    })
}

/// Dense ids, first id in the highest slot, so keys sort as their id tuples.
fn pack(ids: &[u32]) -> Key {
    ids.iter().fold(0, |key, &id| (key << ID_BITS) | Key::from(id))
}

/// How many documents hold each token.
fn token_counts(docs: &Documents, tokens: usize) -> Vec<u64> {
    let chunk = docs.len().div_ceil(rayon::current_num_threads()).max(1);
    (0..docs.len())
        .into_par_iter()
        .chunks(chunk)
        .map(|chunk| {
            let mut counts = vec![0u64; tokens];
            let mut union = Vec::new();
            for doc in chunk {
                let weight = docs.weights[doc];
                if docs.is_single(doc) {
                    for set in docs.sets(doc) {
                        for &id in set {
                            counts[id as usize] += weight;
                        }
                    }
                    continue;
                }
                union.clear();
                for set in docs.sets(doc) {
                    union.extend_from_slice(set);
                }
                union.sort_unstable();
                union.dedup();
                for &id in &union {
                    counts[id as usize] += weight;
                }
            }
            counts
        })
        .reduce(
            || vec![0u64; tokens],
            |mut a, b| {
                for (x, y) in a.iter_mut().zip(b) {
                    *x += y;
                }
                a
            },
        )
}

/// A global key -> count map, sharded so workers merge their local maps in parallel.
struct Counts {
    shards: Vec<Mutex<FxHashMap<Key, u64>>>,
}

impl Counts {
    fn new() -> Self {
        Self {
            shards: (0..1 << SHARD_BITS)
                .map(|_| Mutex::new(FxHashMap::default()))
                .collect(),
        }
    }

    #[expect(clippy::cast_possible_truncation, reason = "folds the key to 64 bits for hashing")]
    fn shard(key: Key) -> usize {
        let folded = (key ^ (key >> 64)) as u64;
        (folded.wrapping_mul(0x9E37_79B9_7F4A_7C15) >> (64 - SHARD_BITS)) as usize
    }

    fn absorb(&self, local: &mut FxHashMap<Key, u64>) {
        let mut parts: Vec<Vec<(Key, u64)>> = vec![Vec::new(); 1 << SHARD_BITS];
        for (key, n) in local.drain() {
            parts[Self::shard(key)].push((key, n));
        }
        for (index, part) in parts.into_iter().enumerate() {
            if part.is_empty() {
                continue;
            }
            let mut shard = self.shards[index]
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            for (key, n) in part {
                *shard.entry(key).or_insert(0) += n;
            }
        }
    }

    fn at_least(self, threshold: u64) -> Vec<(Key, u64)> {
        self.shards
            .into_par_iter()
            .flat_map_iter(|shard| {
                shard
                    .into_inner()
                    .unwrap_or_else(std::sync::PoisonError::into_inner)
                    .into_iter()
                    .filter(move |&(_, n)| n >= threshold)
            })
            .collect()
    }
}

/// Which combinations of one set to count: pairs of kept tokens, or larger
/// combinations of kept tokens whose pairs are all in `pairs` (cliques of the
/// frequent-pair graph).
struct Plan<'a> {
    order: usize,
    keep: &'a [bool],
    pairs: Option<&'a FxHashSet<Key>>,
}

/// Per-set scratch space a worker reuses.
#[derive(Default)]
struct Scratch {
    kept: Vec<u32>,
    /// Row i holds a bit for each j > i whose pair (i, j) is frequent.
    adjacency: Vec<u64>,
    /// Per depth, the tokens every chosen token so far is frequent with.
    candidates: Vec<u64>,
}

impl Plan<'_> {
    fn emit(&self, set: &[u32], scratch: &mut Scratch, out: &mut impl FnMut(Key)) {
        let Scratch {
            kept,
            adjacency,
            candidates,
        } = scratch;
        kept.clear();
        kept.extend(set.iter().copied().filter(|&id| self.keep[id as usize]));
        let k = kept.len();
        if k < self.order {
            return;
        }
        if self.order == 2 {
            for i in 0..k {
                for j in i + 1..k {
                    out(pack(&[kept[i], kept[j]]));
                }
            }
            return;
        }
        let pairs = self.pairs.expect("larger combinations need their frequent pairs");
        let words = k.div_ceil(64);
        adjacency.clear();
        adjacency.resize(k * words, 0);
        for i in 0..k {
            for j in i + 1..k {
                if pairs.contains(&pack(&[kept[i], kept[j]])) {
                    adjacency[i * words + j / 64] |= 1 << (j % 64);
                }
            }
        }
        candidates.clear();
        candidates.resize(self.order * words, 0);
        let mut chosen = [0u32; MAX_ORDER];
        for i in 0..k {
            chosen[0] = kept[i];
            candidates[..words].copy_from_slice(&adjacency[i * words..(i + 1) * words]);
            self.extend(kept, adjacency, candidates, words, &mut chosen, 1, out);
        }
    }

    /// Choose token `depth` from the candidates at `depth - 1`, then go deeper.
    #[expect(clippy::too_many_arguments, reason = "recursion over borrowed scratch")]
    fn extend(
        &self,
        kept: &[u32],
        adjacency: &[u64],
        candidates: &mut [u64],
        words: usize,
        chosen: &mut [u32; MAX_ORDER],
        depth: usize,
        out: &mut impl FnMut(Key),
    ) {
        let level = (depth - 1) * words;
        for w in 0..words {
            let mut bits = candidates[level + w];
            while bits != 0 {
                let j = w * 64 + bits.trailing_zeros() as usize;
                bits &= bits - 1;
                chosen[depth] = kept[j];
                if depth + 1 == self.order {
                    out(pack(&chosen[..self.order]));
                    continue;
                }
                let row = &adjacency[j * words..(j + 1) * words];
                let (lower, upper) = candidates.split_at_mut(level + words);
                let mut any = false;
                for ((next, &have), &with) in upper[..words].iter_mut().zip(&lower[level..]).zip(row) {
                    *next = have & with;
                    any |= *next != 0;
                }
                if any {
                    self.extend(kept, adjacency, candidates, words, chosen, depth + 1, out);
                }
            }
        }
    }
}

/// Document frequencies of the combinations `plan` admits, those reaching `threshold`.
fn count(docs: &Documents, plan: &Plan<'_>, threshold: u64) -> Vec<(Key, u64)> {
    let counts = Counts::new();
    let chunk = (docs.len() / (rayon::current_num_threads() * 16)).max(1);
    (0..docs.len())
        .into_par_iter()
        .with_min_len(chunk)
        .fold(Worker::default, |mut w, doc| {
            let weight = docs.weights[doc];
            let Worker {
                local,
                keys,
                scratch,
            } = &mut w;
            if docs.is_single(doc) {
                for set in docs.sets(doc) {
                    plan.emit(set, scratch, &mut |key| {
                        *local.entry(key).or_insert(0) += weight;
                    });
                }
            } else {
                keys.clear();
                for set in docs.sets(doc) {
                    plan.emit(set, scratch, &mut |key| keys.push(key));
                }
                keys.sort_unstable();
                keys.dedup();
                for &key in keys.iter() {
                    *local.entry(key).or_insert(0) += weight;
                }
            }
            if local.len() >= LOCAL_KEYS {
                counts.absorb(local);
            }
            w
        })
        .for_each(|mut w| counts.absorb(&mut w.local));
    counts.at_least(threshold)
}

#[derive(Default)]
struct Worker {
    local: FxHashMap<Key, u64>,
    keys: Vec<Key>,
    scratch: Scratch,
}

fn main() {
    if let Err(error) = run() {
        eprintln!("collimator-combinations: {error}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), Error> {
    let started = Instant::now();
    let mut data = Vec::new();
    io::stdin().read_to_end(&mut data)?;
    let request = read_request(&data)?;
    drop(data);
    let (threshold, mut found) = select(&request);
    found.par_sort_unstable_by_key(|&(key, _)| {
        let mut ids = [0u32; MAX_ORDER];
        for (slot, dense) in ids.iter_mut().zip(unpack(key, request.order)) {
            *slot = request.tokens[dense as usize];
        }
        ids
    });
    let mut out = BufWriter::with_capacity(1 << 20, io::stdout().lock());
    out.write_all(&threshold.to_le_bytes())?;
    out.write_all(&(found.len() as u64).to_le_bytes())?;
    for &(key, n) in &found {
        for dense in unpack(key, request.order) {
            out.write_all(&request.tokens[dense as usize].to_be_bytes())?;
        }
        out.write_all(&n.to_le_bytes())?;
    }
    out.flush()?;
    eprintln!(
        "collimator-combinations: order {} over {} documents: {} combinations at threshold {} (minimum {}, rank {}) in {:.1}s",
        request.order,
        request.documents.len(),
        found.len(),
        threshold,
        request.minimum,
        request.rank,
        started.elapsed().as_secs_f64()
    );
    Ok(())
}

/// A packed combination's dense ids, in order.
#[expect(
    clippy::cast_possible_truncation,
    reason = "each id is masked to 21 bits"
)]
fn unpack(key: Key, order: usize) -> impl Iterator<Item = u32> {
    (0..order)
        .rev()
        .map(move |slot| ((key >> (slot as u32 * ID_BITS)) & ID_MASK) as u32)
}

/// The highest threshold (never below the minimum) at which at least `rank`
/// combinations qualify, and every combination at or above it.
fn select(request: &Request) -> (u64, Vec<(Key, u64)>) {
    let Request {
        order,
        minimum,
        rank,
        ref tokens,
        ref documents,
    } = *request;
    let per_token = token_counts(documents, tokens.len());
    // `rank` combinations need at least p tokens with C(p, order) >= rank, each
    // at least as frequent as any combination it is part of: no threshold above
    // the p-th highest token count can qualify `rank` combinations.
    let mut sorted = per_token.clone();
    sorted.sort_unstable_by(|a, b| b.cmp(a));
    let needed = (order..=sorted.len()).find(|&p| choose(p, order) >= rank as u128);
    let mut threshold = needed.map_or(minimum, |p| sorted[p - 1].max(minimum));
    loop {
        let found = at_threshold(documents, order, &per_token, threshold);
        eprintln!(
            "collimator-combinations: threshold {threshold}: {} combinations",
            found.len()
        );
        if found.len() >= rank || threshold <= minimum {
            return (threshold, found);
        }
        threshold = (threshold / 2).max(minimum);
    }
}

fn choose(n: usize, k: usize) -> u128 {
    (0..k).fold(1u128, |acc, i| acc * (n - i) as u128 / (i as u128 + 1))
}

/// Every combination counted in at least `threshold` documents, with its exact count.
fn at_threshold(
    docs: &Documents,
    order: usize,
    per_token: &[u64],
    threshold: u64,
) -> Vec<(Key, u64)> {
    let keep: Vec<bool> = per_token.iter().map(|&n| n >= threshold).collect();
    let pair_plan = Plan {
        order: 2,
        keep: &keep,
        pairs: None,
    };
    let pairs = count(docs, &pair_plan, threshold);
    if order == 2 {
        return pairs;
    }
    let frequent: FxHashSet<Key> = pairs.into_iter().map(|(key, _)| key).collect();
    count(
        docs,
        &Plan {
            order,
            keep: &keep,
            pairs: Some(&frequent),
        },
        threshold,
    )
}
