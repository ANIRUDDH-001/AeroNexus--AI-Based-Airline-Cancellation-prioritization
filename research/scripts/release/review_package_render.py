"""Render the AeroNexus technical review from ONE marked-up source into two outputs (local only, no network).

Source: build/src/*.md concatenated in name order. Confidential content is written inline as markers:
    {{C2:key|value|symbol}}     confidential partner parameter      -> NDA-safe shows the symbol
    {{C3:key|value}}            dataset aggregate / metadata         -> NDA-safe shows [R-nn]
    {{C4:key|value}}            derived evaluation metric            -> NDA-safe shows [R-nn] unless --release C4
    {{PS:key|value|pseudonym}}  identifier/code/station/event/period -> NDA-safe shows the stable pseudonym
A "!" after the class (e.g. {{C4!:key|value}}) marks the redaction as MATERIALLY limiting independent verification.
The same key must carry the same value everywhere (asserted).

Outputs
  ../local_unredacted/AeroNexus_technical_review_UNREDACTED.md   (values filled in + full raw ledger appendix)
  ../local_unredacted/redaction_values_LOCAL.json                 (key -> value map, local only)
  ../nda_safe/AeroNexus_technical_review.md                       (redacted)
  ../nda_safe/REDACTION_REGISTER.md                               (one row per redacted key; no values)
Usage (from review_package/): python build/render.py [--release C4]
"""
from __future__ import annotations

import json, pathlib, re, sys
from collections import OrderedDict

B = pathlib.Path(__file__).resolve().parent
PKG = B.parent
ROOT = PKG.parent  # AeroNexus-Confidential
MARK = re.compile(r"\{\{(C2|C3|C4|PS)(!?):([a-z0-9_]+)\|([^|}]*)(?:\|([^}]*))?\}\}")
IMPACT = json.loads((B / "impact.json").read_text(encoding="utf-8"))  # key prefix -> what reviewer cannot check


def impact_for(key: str, cls: str) -> str:
    best = max((p for p in IMPACT if key.startswith(p)), key=len, default="")
    if best:
        return IMPACT[best]
    return {"C2": "Exact partner parameter value; the method is checkable symbolically, magnitudes are not.",
            "C3": "Exact dataset aggregate; the reviewer must take the reported magnitude on trust.",
            "C4": "Exact metric value; only the stated ordinal conclusion can be read."}[cls]


def load_source() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted((B / "src").glob("*.md")))


def collect(text: str):
    keys: "OrderedDict[str, dict]" = OrderedDict()
    section = "front matter"
    for line in text.splitlines():
        h = re.match(r"^(#{1,3}) (.+)", line)
        if h:
            section = MARK.sub(lambda m: m.group(5) or m.group(3), h.group(2)).strip()[:60]
        for m in MARK.finditer(line):
            cls, bang, key, val, extra = m.groups()
            k = keys.setdefault(key, dict(cls=cls, value=val, extra=extra, material=False, sections=[]))
            if k["cls"] != cls:
                raise SystemExit(f"key {key} used with two classes {k['cls']} / {cls}")
            if k["value"] != val:
                raise SystemExit(f"key {key} has two values: {k['value']!r} vs {val!r}")
            if extra and k["extra"] and extra != k["extra"]:
                raise SystemExit(f"key {key} has two symbols/pseudonyms: {k['extra']!r} vs {extra!r}")
            k["extra"] = k["extra"] or extra
            k["material"] |= bool(bang)
            if section not in k["sections"]:
                k["sections"].append(section)
    for key, k in keys.items():
        if k["cls"] in ("C2", "PS") and not k["extra"]:
            raise SystemExit(f"{k['cls']} key {key} needs a symbol/pseudonym")
    ps = [k["extra"] for k in keys.values() if k["cls"] == "PS"]
    dup = {p for p in ps if ps.count(p) > 1}
    if dup:
        raise SystemExit(f"pseudonym reused for different keys: {dup}")
    return keys


def assign_ids(keys, release):
    n = 0
    for k in keys.values():
        if k["cls"] in ("C3", "C4") and k["cls"] not in release:
            n += 1
            k["rid"] = f"R-{n:03d}"
    return keys


def render(text: str, keys, mode: str, release: set) -> str:
    def sub(m):
        cls, _, key, val, _ = m.groups()
        k = keys[key]
        if mode == "full" or cls in release:
            return val
        if cls in ("C2", "PS"):
            return k["extra"]
        return f"[{k['rid']}]"
    return MARK.sub(sub, text)


def ledger_appendix() -> str:
    out = ["", "---", "", "## Appendix Z — Complete raw ledgers (UNREDACTED, local only)", "",
           "Verbatim JSON records from `ledger/*.jsonl`, in append order. Never include this appendix externally.", ""]
    for s in ["data", "experiments", "decisions", "assumptions", "failures", "requirements"]:
        out += [f"### ledger/{s}.jsonl", "", "```json"]
        out += (ROOT / "ledger" / f"{s}.jsonl").read_text(encoding="utf-8").splitlines()
        out += ["```", ""]
    return "\n".join(out)


def register(keys, release) -> str:
    items = list(keys.items())
    red = [(x, k) for x, k in items if k.get("rid")]
    mat = [(x, k) for x, k in red if k["material"]]
    c2 = [(x, k) for x, k in items if k["cls"] == "C2"]
    ps = [(x, k) for x, k in items if k["cls"] == "PS"]
    sec = lambda k: "; ".join(k["sections"])  # noqa: E731
    out = ["# Redaction register — AeroNexus technical review (NDA-safe edition)", "",
           "Every value withheld from `AeroNexus_technical_review.md` is listed here **without its value**.",
           "Classes: C2 = confidential partner parameter (shown as a symbol); C3 = dataset aggregate or metadata;",
           "C4 = derived evaluation metric; PS = identifier replaced by a stable pseudonym.",
           f"Classes released in this render: {', '.join(sorted(release)) or 'none'}.", "",
           f"Totals: {len(red)} redacted values, {len(mat)} of them flagged as MATERIALLY limiting independent "
           f"verification; {len(c2)} symbolic partner parameters; {len(ps)} pseudonymised identifiers.", "",
           "## 1. Redactions that materially limit independent verification", "",
           "| ID | Key | Class | Sections | What the reviewer cannot check |", "|---|---|---|---|---|"]
    out += [f"| {k['rid']} | `{x}` | {k['cls']} | {sec(k)} | {impact_for(x, k['cls'])} |" for x, k in mat]
    out += ["", "## 2. Symbolic partner parameters (C2) — all material", "",
            "| Symbol | Key | Sections | Limitation |", "|---|---|---|---|"]
    out += [f"| {k['extra']} | `{x}` | {sec(k)} | {impact_for(x, 'C2')} |" for x, k in c2]
    out += ["", "## 3. Pseudonymised identifiers (PS)", "",
            "Pseudonyms are stable within the document, so cross-references between sections stay checkable.", "",
            "| Pseudonym | Key | Sections |", "|---|---|---|"]
    out += [f"| {k['extra']} | `{x}` | {sec(k)} |" for x, k in ps]
    out += ["", "## 4. Other redactions (not individually material)", "",
            "| ID | Key | Class | Sections | Limitation |", "|---|---|---|---|---|"]
    out += [f"| {k['rid']} | `{x}` | {k['cls']} | {sec(k)} | {impact_for(x, k['cls'])} |" for x, k in red if not k["material"]]
    return "\n".join(out) + "\n"


def main():
    release = set()
    if "--release" in sys.argv:
        release = set(sys.argv[sys.argv.index("--release") + 1].split(","))
        assert release <= {"C4"}, "only C4 may be released by flag; C2/C3/PS need a source edit and explicit approval"
    text = load_source()
    keys = assign_ids(collect(text), release)
    full = render(text, keys, "full", release).replace("NDA-SAFE EDITION", "UNREDACTED LOCAL EDITION — CONFIDENTIAL, DO NOT SHARE")
    safe = render(text, keys, "nda", release)
    assert "{{" not in safe and "}}" not in safe, "unrendered marker in NDA-safe output"
    (PKG / "local_unredacted").mkdir(exist_ok=True); (PKG / "nda_safe").mkdir(exist_ok=True)
    (PKG / "local_unredacted" / "AeroNexus_technical_review_UNREDACTED.md").write_text(full + ledger_appendix(), encoding="utf-8")
    (PKG / "local_unredacted" / "redaction_values_LOCAL.json").write_text(json.dumps(keys, indent=1, ensure_ascii=False), encoding="utf-8")
    (PKG / "nda_safe" / "AeroNexus_technical_review.md").write_text(safe, encoding="utf-8")
    (PKG / "nda_safe" / "REDACTION_REGISTER.md").write_text(register(keys, release), encoding="utf-8")
    n = {c: sum(1 for k in keys.values() if k["cls"] == c) for c in ("C2", "C3", "C4", "PS")}
    print("keys", n, "| redacted ids", sum(1 for k in keys.values() if k.get("rid")),
          "| material", sum(1 for k in keys.values() if k.get("rid") and k["material"]))


if __name__ == "__main__":
    main()
