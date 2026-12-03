"""Fast paths in report extraction must equal the original character loops exactly."""
import random

import pytest

from collimator import features as f

_DIGITS = list(f._Z85_DIGITS)


def _reference_decode(window):
    """The decoder as it was before the vectorized paths, kept verbatim as the oracle."""
    text, legacy, plain = window.get("s"), window.get("b"), window.get("t")
    if sum(value is not None for value in (text, legacy, plain)) != 1:
        raise ValueError("context window must contain exactly one of s, b or t")
    if plain is not None:
        if not isinstance(plain, str):
            raise ValueError("legacy context text must be a string")
        return plain.encode("utf-8", errors="replace")
    if text is not None:
        if not isinstance(text, str):
            raise ValueError("context byte text must be a string")
        values = [ord(char) for char in text]
        if any(value == 0 or value > 256 for value in values):
            raise ValueError("invalid context byte text")
        return bytes(0 if value == 256 else value for value in values)
    if not isinstance(legacy, str) or len(legacy) % 5 == 1:
        raise ValueError("invalid context Z85 input")
    output = bytearray()
    for start in range(0, len(legacy), 5):
        chunk = legacy[start:start + 5]
        value = 0
        for char in chunk:
            if char not in f._Z85_DIGITS:
                raise ValueError("invalid context Z85 digit")
            value = value * 85 + f._Z85_DIGITS[char]
        for _ in range(5 - len(chunk)):
            value = value * 85 + 84
        if value > 0xffffffff:
            raise ValueError("context Z85 group overflows four bytes")
        output.extend(value.to_bytes(4, "big")[:4 if len(chunk) == 5 else len(chunk) - 1])
    return bytes(output)


def _outcome(function, window):
    try:
        return "ok", function(window)
    except ValueError as error:
        return "error", str(error)


def _windows(rng):
    alphabets = {
        "s": [chr(c) for c in (1, 9, 10, 65, 97, 127, 128, 200, 255, 256)],
        "s-bad": [chr(c) for c in (0, 1, 65, 255, 256, 257, 0x1F600)],
        "b": _DIGITS,
        "b-bad": _DIGITS + [" ", "\"", "\\", "~", "é", "Ā"],
    }
    for _ in range(4000):
        kind = rng.choice(list(alphabets))
        length = rng.choice([0, 1, 2, 4, 5, 6, 9, 10, 11, 14, 15, 16, 31, 60, 200])
        body = "".join(rng.choice(alphabets[kind]) for _ in range(length))
        if kind == "b" and rng.random() < 0.3 and len(body) >= 5:
            body = "#####" + body[5:]  # the highest group: overflows four bytes
        yield {"s": body} if kind.startswith("s") else {"b": body}
    yield from ({"t": "plain é"}, {"t": 5}, {}, {"s": "a", "b": "00000"}, {"s": 3}, {"b": 3})


def test_context_window_decoding_matches_the_original_loops():
    rng = random.Random(20261203)
    seen = {"ok": 0, "error": 0}
    for window in _windows(rng):
        expected = _outcome(_reference_decode, window)
        assert _outcome(f._decode_context_window, window) == expected, window
        seen[expected[0]] += 1
    assert seen["ok"] > 1000 and seen["error"] > 300  # both sides of the contract were exercised


def test_the_zero_byte_stand_in_and_nul_are_preserved():
    assert f._decode_context_window({"s": "aĀb"}) == b"a\x00b"
    with pytest.raises(ValueError, match="invalid context byte text"):
        f._decode_context_window({"s": "a\x00b"})


def _reference_normalize(value, *, max_len=96):
    token = str(value or "").strip()
    if not token:
        return ""
    token = " ".join(token.split())
    if len(token) > max_len:
        token = token[:max_len]
    return token


def test_vocab_token_normalization_matches_the_original():
    rng = random.Random(7)
    pieces = ["a", "B", " ", "\t", "\n", "x" * 40, "lib!name", "é", "  ", "0"]
    values = ["", " ", None, 0, 5, 3.5, True, b"bytes", ("t",), "x" * 300]
    values += ["".join(rng.choice(pieces) for _ in range(rng.randrange(0, 12))) for _ in range(3000)]
    for value in values:
        for max_len in (96, 8, 0):
            assert f._normalize_vocab_token(value, max_len=max_len) == _reference_normalize(value, max_len=max_len)

    class Text(str):
        pass
    assert f._normalize_vocab_token(Text("  a  b ")) == "a b"


def _reference_backfill(metrics):
    """Verbatim _backfill_renamed_metrics from before the present-groups index."""
    result = metrics
    copied_groups = set()
    for equivalents in f._METRIC_EQUIVALENTS:
        source = next(((group, field) for group, field in equivalents
                       if isinstance(metrics.get(group), dict) and field in metrics[group]), None)
        if source is None:
            continue
        value = metrics[source[0]][source[1]]
        for group, field in equivalents:
            original = metrics.get(group, {})
            if not isinstance(original, dict) or field in original:
                continue
            if result is metrics:
                result = dict(metrics)
            if group not in copied_groups:
                result[group] = dict(original)
                copied_groups.add(group)
            result[group][field] = value
    return result


def test_backfill_renamed_metrics_matches_the_original_loop():
    import copy

    rng = random.Random(20261203)
    spellings = [(group, field) for equivalents in f._METRIC_EQUIVALENTS for group, field in equivalents]
    noise = [("strings", "count"), ("pe", "imphash_len"), ("file", "entropy"), ("unrelated", "x")]
    values = [0, 1, 7, 2.5, None, "s", [], False]
    checked = changed = 0
    for _ in range(4000):
        metrics = {}
        for group, field in rng.sample(spellings, rng.randint(0, 12)) + rng.sample(noise, rng.randint(0, 3)):
            if group not in metrics:
                metrics[group] = {} if rng.random() > 0.08 else rng.choice([None, 3, "x", []])
            if isinstance(metrics[group], dict):
                metrics[group][field] = rng.choice(values)
        for _extra in range(rng.randint(0, 2)):
            metrics[rng.choice(["pe", "zip", "meta"])] = rng.choice([{}, None, 5])
        snapshot = copy.deepcopy(metrics)
        expected = _reference_backfill(metrics)
        actual = f._backfill_renamed_metrics(metrics)
        assert actual == expected
        assert metrics == snapshot, "stored report was mutated"
        assert (actual is metrics) == (expected is metrics)
        checked += 1
        changed += expected is not metrics
    assert changed > 500 and checked - changed > 100


def test_backfill_renamed_metrics_passes_unrelated_metrics_through():
    metrics = {"strings": {"entropy_note": 3}, "meta": 5}
    assert f._backfill_renamed_metrics(metrics) is metrics
    assert f._backfill_renamed_metrics({}) == {}


def test_string_normalization_is_exact_for_every_code_point():
    """The no-split fast path claims printable strings have no whitespace but ' ' to collapse."""
    import sys

    for cp in range(sys.maxunicode + 1):
        c = chr(cp)
        for text in (f"a{c}b", f"{c}ab", f"ab{c}", f"a{c}{c}b", f"a {c}b", f"a{c} b", c):
            for max_len in (96, 3):
                assert f._normalize_str_token(text, max_len) == _reference_normalize(text, max_len=max_len), (cp, text)
    for text in ("", " ", "  ", "ab", "a b", "a  b", " ab", "ab ", "x" * 300, "x" * 95 + " y"):
        assert f._normalize_str_token(text, 96) == _reference_normalize(text)


def _reference_file_symbols(file_entry):
    """Verbatim _file_symbols from before the straight-line paths, with the original normalizer."""
    norm = _reference_normalize
    symbols = set()
    for raw in f.file_imports(file_entry):
        if isinstance(raw, (list, tuple)):
            lib = f._tuple_string(raw, 0)
            name = f._tuple_string(raw, 1)
            name_sym = norm(name)
            if len(name_sym) >= 2:
                symbols.add(name_sym)
            raw = f"{lib}!{name}" if lib and name else name or lib
        if isinstance(raw, dict):
            raw = raw.get("n") or raw.get("name") or raw.get("symbol")
        sym = norm(raw)
        if len(sym) >= 2:
            symbols.add(sym)
    facts = f.file_facts(file_entry)
    for raw in f._alias(facts, "exp", "x") or []:
        name = f._tuple_string(raw, 0) if isinstance(raw, (list, tuple)) else raw
        sym = norm(name)
        if len(sym) >= 2:
            symbols.add(sym)
    for raw in (facts.get("funcs") or facts.get("fn")) or []:
        name = f._tuple_string(raw, 0) if isinstance(raw, (list, tuple)) else raw
        sym = norm(name)
        if len(sym) >= 2:
            symbols.add(sym)
    for raw in f._alias(facts, "tgt", "ct") or []:
        sym = norm(raw)
        if len(sym) >= 2:
            symbols.add(sym)
    for raw in f._alias(facts, "mbr", "mc") or []:
        sym = norm(raw)
        if len(sym) >= 2:
            symbols.add(sym)
    return symbols


def test_file_symbols_match_the_original_for_every_report_shape():
    rng = random.Random(11)
    words = ["", "a", "ab", " ab", "ab ", "a  b", "kernel32.dll", "CreateFileW", "x" * 120, "é", "a\tb", " q ", "os.path.join"]
    odd = [None, 0, 5, 2.5, True, [], ["only"], ["a", None], [None, "ab"], ["ab", 5], ("lib", "name"), {"n": "ab"},
           {"name": " cd "}, {"symbol": "ef"}, {}, ("t",), [["nested"], "x"]]

    def item(shape):
        pick = rng.random()
        if pick < 0.12:
            return rng.choice(odd)
        if shape == "pair":
            return [rng.choice(words), rng.choice(words)]
        if shape == "named":
            return [rng.choice(words)] + ([rng.choice(words)] if rng.random() < 0.4 else [])
        return rng.choice(words)

    def entry():
        facts = {}
        for keys, shape in ((("imp", "i"), "pair"), (("exp", "x"), "named"), (("funcs", "fn"), "named"),
                            (("tgt", "ct"), "str"), (("mbr", "mc"), "str")):
            if rng.random() < 0.8:
                value = [item(shape) for _ in range(rng.randrange(0, 9))]
                if rng.random() < 0.05:
                    value = rng.choice([None, "text", {}])
                facts[rng.choice(keys)] = value
        shape = rng.choice([{"facts": facts}, {"fact": facts}, {"ff": facts}, {"is": [item("pair") for _ in range(3)]}, {}])
        return shape

    nonempty = 0
    for _ in range(6000):
        file_entry = entry()
        expected = _reference_file_symbols(file_entry)
        assert f._file_symbols(file_entry) == expected, file_entry
        assert f._file_symbols(file_entry) == expected, "cached import pairs must give the same answer"
        nonempty += bool(expected)
    assert nonempty > 3000


def test_import_pair_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(f, "_IMPORT_PAIR_SYMBOLS", {})
    monkeypatch.setattr(f, "_IMPORT_PAIR_SYMBOLS_MAX", 8)
    for n in range(100):
        entry = {"facts": {"imp": [[f"lib{n}.dll", f"Fn{n}"]]}}
        assert f._file_symbols(entry) == {f"Fn{n}", f"lib{n}.dll!Fn{n}"}
    assert len(f._IMPORT_PAIR_SYMBOLS) <= 8



def test_whole_list_fast_paths_agree_with_the_per_item_loops():
    clean = ["kernel32.dll", "CreateFileW", "os.path.join", "é!ab", "x" * 96]
    assert f._all_normal_names(clean)
    for bad in ([], ["a"], ["ab", ""], ["ab", " cd"], ["ab", "cd "], ["ab", "c  d"], ["ab", "c\td"], ["ab", "cd\n"],
                ["x" * 97], ["ab", 5], ("ab", "cd"), None, "ab", ["ab", "c |d"], ["ab", " cd"], ["ab", "cd "]):
        assert not f._all_normal_names(bad), bad
    for facts in ({"tgt": clean, "mbr": clean[:2]}, {"ct": clean + ["a b"], "mc": ["ab", " cd"]},
                  {"tgt": ["ab", "c  d"], "mbr": ["x |y", "zz"]}, {"imp": [["a.dll", "Fn"]] * 3 + [["b.dll", "Gn"]]},
                  {"imp": [["a.dll", "Fn"], ["only"], ["x", "y", "z"], ["l", None]]},
                  {"i": [["a.dll", "Fn"], ("t", "u")]}, {"imp": [["a.dll", "Fn"]] * 2, "tgt": clean}):
        entry = {"facts": facts}
        expected = _reference_file_symbols(entry)
        assert f._file_symbols(entry) == expected, facts
        assert f._file_symbols(entry) == expected, facts  # second time: from the pair cache


def test_alias_returns_the_first_non_none_value_like_the_loop_it_replaced():
    def reference(obj, *keys):
        for key in keys:
            value = obj.get(key)
            if value is not None:
                return value
        return None

    rng = random.Random(3)
    names = ["a", "b", "c", "d", "e", "f"]
    values = [None, 0, "", [], {}, False, 5, "x"]
    for _ in range(3000):
        obj = {k: rng.choice(values) for k in rng.sample(names, rng.randint(0, 6))}
        keys = rng.sample(names, rng.randint(1, 6))
        assert f._alias(obj, *keys) == reference(obj, *keys), (obj, keys)
        assert type(f._alias(obj, *keys)) is type(reference(obj, *keys))


def test_finding_id_matches_the_unmemoized_translation(monkeypatch):
    monkeypatch.setattr(f, "_TRAINED_FINDING_IDS", {})
    monkeypatch.setattr(f, "_TRAINED_FINDING_IDS_MAX", 5)
    legacy = list(f._LEGACY_SIGNATURE_IDS) + ["metadata/signature/x::y", "well-known/app::z", "", "a/b"]

    def reference(finding):
        fid = f._alias(finding, "id", "i")
        return f.legacy_finding_id(fid) if isinstance(fid, str) else fid

    class Name(str):
        pass

    findings = [{"id": v} for v in legacy] + [{"i": v} for v in legacy] + [{"id": None, "i": "a/b"}, {"i": 7}, {"id": 0},
                {}, {"id": ["x"]}, {"id": Name("a/b")}, {"id": "", "i": "a/b"}]
    for _ in range(3):  # repeated: cold, warm, and across the 5-entry cap
        for finding in findings:
            assert f.finding_id(finding) == reference(finding), finding
    assert len(f._TRAINED_FINDING_IDS) <= 5
