//! Stored reports of older generations (v4-v7), rewritten as the current one.
//!
//! Collimator's Python walk reads every generation through key aliases: the
//! first non-null of the current key and its older spellings (`features._alias`).
//! This applies the same resolution once, up front, and keeps only what that
//! walk reads, so scan featurizes the file as Python does. A shape it does not
//! map (an import that is neither a name nor a `[library, name]` list, …) is
//! refused: the row then goes to Python, as every older report did before.
//!
//! Spellings, newest first, as `features.py` resolves them:
//!
//! | current  | older                    |
//! |----------|--------------------------|
//! | traits   | find (v7), ts (v4-v6)    |
//! | facts    | fact (v7), ff (v5-v6)    |
//! | risk     | x                        |
//! | mol      | f                        |
//! | metrics  | facts.met, facts.m, ms   |
//! | imp      | facts.i, is              |
//! | exp      | facts.x                  |
//! | funcs    | facts.fn                 |
//! | tgt, mbr | facts.ct, facts.mc       |
//!
//! A finding: id/i, crit/l, conf/c, atk/a, mbc/m, desc/d/description.
//!
//! A context window (`ctx`): v7 placed it by `a` (offset) and `l` (line) and
//! held its bytes as Z85 `b` or, in schema 7, plain text `t`; the current one
//! is placed by `ln` and holds byte text `s` or Z85 `b`. The walk reads only
//! the bytes, so the place is carried over as given and `t` becomes `s`.

use serde_json::{Map, Value};

/// The first of `keys` whose value is present and not null, taken out of `object`.
fn alias(object: &mut Map<String, Value>, keys: &[&str]) -> Option<Value> {
    let mut found = None;
    for key in keys {
        match object.remove(*key) {
            Some(Value::Null) | None => {}
            Some(value) if found.is_none() => found = Some(value),
            Some(_) => {}
        }
    }
    found
}

/// Python's truth: null, false, 0, "", [] and {} are false.
fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// `value or []` as a list; None when it is a true value that is not a list.
fn list_or_empty(value: Option<Value>) -> Option<Vec<Value>> {
    match value {
        Some(Value::Array(items)) => Some(items),
        Some(other) if truthy(&other) => None,
        _ => Some(Vec::new()),
    }
}

/// The name an export or function entry gives: a string, or a list led by one.
fn leading_name(entry: Value) -> Option<Value> {
    match entry {
        Value::String(_) => Some(Value::Array(vec![entry])),
        Value::Array(mut items) if items.first().is_some_and(Value::is_string) => {
            items.truncate(1);
            Some(Value::Array(items))
        }
        _ => None,
    }
}

/// An import as `[library, name]`: a bare name has no library.
fn import_pair(entry: Value) -> Option<Value> {
    match entry {
        Value::String(name) => Some(Value::Array(vec![Value::String(String::new()), Value::String(name)])),
        Value::Array(mut items)
            if items.len() > 1 && items[0].is_string() && items[1].is_string() =>
        {
            items.truncate(2);
            Some(Value::Array(items))
        }
        _ => None,
    }
}

fn mapped(items: Vec<Value>, map: fn(Value) -> Option<Value>) -> Option<Value> {
    items.into_iter().map(map).collect::<Option<Vec<_>>>().map(Value::Array)
}

fn strings(items: Vec<Value>) -> Option<Value> {
    items.iter().all(Value::is_string).then_some(Value::Array(items))
}

/// Bytes as cleave's byte text: one code point per byte, NUL as U+0100.
fn byte_text(data: &[u8]) -> String {
    data.iter().map(|&b| if b == 0 { '\u{100}' } else { char::from(b) }).collect()
}

/// One context window as the current generation holds it.
fn context_window(value: Value) -> Option<Value> {
    let Value::Object(mut old) = value else {
        return None;
    };
    let mut new = Map::new();
    let place = match old.remove("ln") {
        Some(Value::Null) | None => old.remove("a"),
        found => found,
    };
    new.insert("ln".into(), place.filter(Value::is_u64).unwrap_or_else(|| 0.into()));
    // Exactly one of s, b, t, as Python's _decode_context_window requires.
    let mut bytes = ["s", "b", "t"].map(|key| old.remove(key).filter(|v| !v.is_null()));
    match &mut bytes {
        [Some(text), None, None] => new.insert("s".into(), text.take()),
        [None, Some(z85), None] => new.insert("b".into(), z85.take()),
        [None, None, Some(Value::String(plain))] => new.insert("s".into(), byte_text(plain.as_bytes()).into()),
        _ => return None,
    };
    Some(Value::Object(new))
}

/// One finding with only the keys the walk reads, under their current names.
fn finding(value: Value) -> Option<Value> {
    let Value::Object(mut old) = value else {
        return None;
    };
    let mut new = Map::new();
    for (key, older) in [
        ("id", &["id", "i"][..]),
        ("crit", &["crit", "l"]),
        ("conf", &["conf", "c"]),
        ("atk", &["atk", "a"]),
        ("mbc", &["mbc", "m"]),
        ("desc", &["desc", "d", "description"]),
    ] {
        if let Some(value) = alias(&mut old, older) {
            new.insert(key.into(), value);
        }
    }
    Some(Value::Object(new))
}

/// Rewrite an older stored report as the current generation, in place.
///
/// # Errors
///
/// The part of it whose shape this does not map; the caller then refuses the
/// report, as for any older generation.
pub fn to_current(object: &mut Map<String, Value>) -> Result<(), &'static str> {
    // A whole multi-file report stored as one: not a per-file report at all.
    if object.contains_key("fs") {
        return Err("a multi-file `fs` listing");
    }
    let findings = list_or_empty(alias(object, &["traits", "find", "ts"])).ok_or("findings not a list")?;
    let findings = findings
        .into_iter()
        .map(finding)
        .collect::<Option<Vec<_>>>()
        .ok_or("a finding not an object")?;

    let mut facts = match alias(object, &["facts", "fact", "ff"]) {
        Some(Value::Object(facts)) => facts,
        _ => Map::new(),
    };
    let read_facts = !facts.is_empty();
    let metrics = match read_facts.then(|| alias(&mut facts, &["metrics", "met", "m"])).flatten() {
        Some(metrics @ Value::Object(_)) => Some(metrics),
        _ => match object.remove("ms") {
            Some(metrics @ Value::Object(_)) => Some(metrics),
            _ => None,
        },
    };
    let imports = match read_facts.then(|| alias(&mut facts, &["imp", "i"])).flatten() {
        Some(found) => found,
        None => object.remove("is").unwrap_or(Value::Null),
    };
    let imports = match imports {
        Value::Array(items) => items,
        _ => Vec::new(),
    };
    let exports = list_or_empty(alias(&mut facts, &["exp", "x"])).ok_or("exports not a list")?;
    let functions = match facts.remove("funcs") {
        Some(funcs) if truthy(&funcs) => Some(funcs),
        _ => facts.remove("fn"),
    };
    let functions = list_or_empty(functions).ok_or("functions not a list")?;
    let targets = list_or_empty(alias(&mut facts, &["tgt", "ct"])).ok_or("targets not a list")?;
    let members = list_or_empty(alias(&mut facts, &["mbr", "mc"])).ok_or("members not a list")?;

    let mut new = Map::new();
    if let Some(metrics) = metrics {
        new.insert("metrics".into(), metrics);
    }
    new.insert("imp".into(), mapped(imports, import_pair).ok_or("an import of another shape")?);
    new.insert("exp".into(), mapped(exports, leading_name).ok_or("an export of another shape")?);
    new.insert("funcs".into(), mapped(functions, leading_name).ok_or("a function of another shape")?);
    new.insert("tgt".into(), strings(targets).ok_or("a target not a string")?);
    new.insert("mbr".into(), strings(members).ok_or("a member not a string")?);

    let risk = alias(object, &["risk", "x"]);
    let formula = alias(object, &["mol", "f"]);
    let context = match object.remove("ctx") {
        Some(Value::Array(windows)) => Some(mapped(windows, context_window).ok_or("a context window of another shape")?),
        Some(Value::Null) | None => None,
        Some(_) => return Err("context not a list"),
    };
    // Everything else an older report held, none of which the walk reads.
    object.clear();
    object.insert("traits".into(), Value::Array(findings));
    object.insert("facts".into(), Value::Object(new));
    if let Some(risk) = risk {
        object.insert("risk".into(), risk);
    }
    if let Some(formula) = formula {
        object.insert("mol".into(), formula);
    }
    if let Some(context) = context {
        object.insert("ctx".into(), context);
    }
    Ok(())
}
