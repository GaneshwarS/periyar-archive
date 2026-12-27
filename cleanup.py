"""
Periyar Archive - OCR cleanup

Two steps:

  python cleanup.py scan
      Reads corrected/, changes nothing. Writes two lists for you to review:
        review/suggested_corrections.csv  - rare words that look like OCR misreads
        review/repeated_lines.csv         - lines repeated many times (running headers)
      Type y in the "approve" column for the ones you want fixed.

  python cleanup.py apply
      Reads corrected/ again and writes cleaned copies to cleaned/.
      Applies: Unicode normalisation, removal of invisible characters,
      Tamil pulli in place of pulli marks from other scripts,
      joining of broken lines, and ONLY the corrections and header lines
      you approved. Your corrected/ folder is never modified.
"""

import csv
import difflib
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict

SOURCE_DIR = "corrected"
REVIEW_DIR = "review"
OUTPUT_DIR = "cleaned"
CORRECTIONS_CSV = os.path.join(REVIEW_DIR, "suggested_corrections.csv")
REPEATED_CSV = os.path.join(REVIEW_DIR, "repeated_lines.csv")

# Leave the opening of each document alone for line joining and header removal,
# so your hand-corrected title pages keep their layout.
SKIP_FIRST_CHARS = 4000

# Suggested-correction thresholds
RARE_MAX = 2          # a word seen this many times or fewer counts as rare
COMMON_MIN = 30       # the suggested replacement must appear at least this often
MIN_WORD_LEN = 4      # ignore very short words

# Repeated-line thresholds
REPEAT_MIN = 8        # a line must repeat at least this often to be listed
REPEAT_MAX_LEN = 80   # and be no longer than this

CONTENT_START = '<div id="content">'
TAMIL_WORD = re.compile(r"[\u0B80-\u0BFF]+")
INVISIBLE = ["\u200b", "\ufeff", "\u00ad"]   # zero-width space, BOM, soft hyphen
# Tamil vowel signs, pulli (virama), anusvara and the au length mark
SIGNS = set(chr(c) for c in range(0x0BBE, 0x0BCE)) | {"\u0B82", "\u0BD7"}
TERMINAL = (".", "?", "!", ":", ";", '"', "\u201d", "\u2019", ")", "]", "|", "\u0964")
NEW_ITEM = re.compile(r"^(\d+[.)]|[-\u2022*])\s")
NUMBER_LINE = re.compile(r"^\d{1,4}$")
# The Anaimuthu running header in any OCR spelling, e.g. "பெரியார் ஈட வெ: ரச சிந்தனைகள்:"
# Only removed when it comes straight after a page number line.
TITLE_HEADER = re.compile(r"^பெரிய\S*.{0,35}சிந்தனைகள்\S*$")
NUM_PLUS_HEADER = re.compile(r"^(\d{1,4})\s+பெரிய\S*.{0,35}சிந்தனைகள்\S*$")
HEADER_FIRST_HALF = re.compile(r"^பெரிய\S*$")
HEADER_SECOND_HALF = re.compile(r"^.{0,30}சிந்தனைகள்\S*$")


def list_files():
    return [f for f in sorted(os.listdir(SOURCE_DIR))
            if f.endswith(".html") and f not in ("index.html", "about.html")]


def split_html(html, filename):
    """Return (before, content, after), or None if the file can't be handled safely."""
    start = html.find(CONTENT_START)
    if start == -1:
        print(f"  SKIPPED {filename}: no content block found")
        return None
    body_start = start + len(CONTENT_START)
    end = html.find("</div>", body_start)
    if end == -1:
        print(f"  SKIPPED {filename}: content block never closes")
        return None
    content = html[body_start:end]
    if "<div" in content:
        print(f"  SKIPPED {filename}: unexpected HTML inside the text, left untouched")
        return None
    return html[:body_start], content, html[end:]


WRONG_SCRIPT_PULLI = re.compile(r"(?<=[\u0B95-\u0BB9])[\u094D\u0DCA\u0D4D\u09CD\u0C4D\u0CCD]")
ZWNJ_AFTER_PULLI = re.compile(r"(?<=\u0BCD)\u200C")


def normalise(text):
    for ch in INVISIBLE:
        text = text.replace(ch, "")
    text = unicodedata.normalize("NFC", text)
    # A pulli from another script (Hindi, Sinhala, Malayalam, ...) after a Tamil letter
    text = WRONG_SCRIPT_PULLI.sub("\u0BCD", text)
    # Invisible joiner after a pulli: meaningless in Tamil, but breaks exact search
    text = ZWNJ_AFTER_PULLI.sub("", text)
    return text


def skeleton(word):
    return "".join(c for c in word if c not in SIGNS)


def one_edit_apart(a, b):
    if abs(len(a) - len(b)) > 1:
        return False
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    changed = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            changed += max(i2 - i1, j2 - j1)
    return changed == 1


def load_all():
    docs = {}
    for f in list_files():
        with open(os.path.join(SOURCE_DIR, f), "r", encoding="utf-8") as fh:
            html = fh.read()
        parts = split_html(html, f)
        if parts:
            docs[f] = parts
    return docs


def scan():
    os.makedirs(REVIEW_DIR, exist_ok=True)
    docs = load_all()
    print(f"Scanning {len(docs)} documents...")

    freq = Counter()
    line_counts = Counter()
    line_files = defaultdict(set)
    texts = {}
    for f, (_, content, _) in docs.items():
        text = normalise(content)
        texts[f] = text
        freq.update(TAMIL_WORD.findall(text))
        for line in text[SKIP_FIRST_CHARS:].split("\n"):
            s = line.strip()
            if s and len(s) <= REPEAT_MAX_LEN and not NUMBER_LINE.match(s):
                line_counts[s] += 1
                line_files[s].add(f)

    groups = defaultdict(list)
    for w in freq:
        groups[skeleton(w)].append(w)

    suggestions = []
    for words in groups.values():
        if len(words) < 2:
            continue
        commons = [w for w in words if freq[w] >= COMMON_MIN]
        if not commons:
            continue
        for rare in words:
            if freq[rare] > RARE_MAX or len(rare) < MIN_WORD_LEN:
                continue
            matches = [c for c in commons if c != rare and one_edit_apart(rare, c)]
            if matches:
                best = max(matches, key=lambda c: freq[c])
                suggestions.append((rare, best))

    # Find one example sentence for every suggested word in a single pass
    wanted = {rare for rare, _ in suggestions}
    examples = {}
    for f, text in texts.items():
        if len(examples) == len(wanted):
            break
        for m in TAMIL_WORD.finditer(text):
            w = m.group()
            if w in wanted and w not in examples:
                a, b = max(0, m.start() - 40), min(len(text), m.end() + 40)
                examples[w] = (text[a:b].replace("\n", " "), f)

    rows = []
    for rare, best in suggestions:
        example, where = examples.get(rare, ("", ""))
        rows.append(["", rare, freq[rare], best, freq[best], example, where])
    rows.sort(key=lambda r: -r[4])

    with open(CORRECTIONS_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["approve", "wrong", "wrong_count", "correct", "correct_count", "example", "file"])
        w.writerows(rows)

    repeated = [(s, n, len(line_files[s])) for s, n in line_counts.items() if n >= REPEAT_MIN]
    repeated.sort(key=lambda r: -r[1])
    with open(REPEATED_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["approve", "line", "count", "files"])
        for s, n, nf in repeated:
            w.writerow(["", s, n, nf])

    print(f"  {len(rows)} suggested corrections -> {CORRECTIONS_CSV}")
    print(f"  {len(repeated)} repeated lines      -> {REPEATED_CSV}")
    print("Nothing was changed. Mark the ones you want with y in the approve column,")
    print("save the files, then run: python cleanup.py apply")


def approved_rows(path):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        return [r for r in csv.DictReader(fh)
                if (r.get("approve") or "").strip().lower() in ("y", "yes")]


def join_lines(text):
    paragraphs = re.split(r"\n[ \t]*\n", text)
    out = []
    joins = 0
    for p in paragraphs:
        merged = ""
        for line in p.split("\n"):
            s = line.strip()
            if not s:
                continue
            if not merged:
                merged = s
            elif (merged.endswith(TERMINAL) or NEW_ITEM.match(s)
                  or NUMBER_LINE.match(s) or NUMBER_LINE.match(merged.split("\n")[-1])):
                merged += "\n" + s
            elif merged.endswith("-") and not merged.endswith(" -"):
                merged += s
                joins += 1
            else:
                merged += " " + s
                joins += 1
        if merged:
            out.append(merged)
    return "\n\n".join(out), joins


def apply():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    corrections = {r["wrong"].strip(): r["correct"].strip()
                   for r in approved_rows(CORRECTIONS_CSV)
                   if r["wrong"].strip() and r["correct"].strip()}
    headers = {r["line"].strip() for r in approved_rows(REPEATED_CSV) if r["line"].strip()}
    print(f"Approved: {len(corrections)} word corrections, {len(headers)} repeated lines to remove")

    word_patterns = [(re.compile(r"(?<![\u0B80-\u0BFF])" + re.escape(w) + r"(?![\u0B80-\u0BFF])"), c)
                     for w, c in corrections.items()]

    docs = load_all()
    for f, (before, content, after) in docs.items():
        text = normalise(content)
        head, rest = text[:SKIP_FIRST_CHARS], text[SKIP_FIRST_CHARS:]
        # keep the skipped region ending on a whole line
        cut = rest.find("\n")
        if cut != -1:
            head, rest = head + rest[:cut + 1], rest[cut + 1:]

        removed = 0
        kept = []
        prev = ["", ""]   # last two non-empty lines kept
        for line in rest.split("\n"):
            s = line.strip()
            if s in headers:
                removed += 1
                continue
            if len(s) < 60:
                # "366 பெரியார் ஈ. வெ. ரா. சிந்தனைகள்" -> keep only the page number
                m = NUM_PLUS_HEADER.match(s)
                if m:
                    kept.append(m.group(1))
                    prev = [prev[1], m.group(1)]
                    removed += 1
                    continue
                # header on its own line straight after a page number
                if NUMBER_LINE.match(prev[1]) and TITLE_HEADER.match(s):
                    removed += 1
                    continue
                # header split over two lines: "பெரியார்:" then "ஈட வெ. ரா. சிந்தனைகள்"
                if (NUMBER_LINE.match(prev[0]) and HEADER_FIRST_HALF.match(prev[1])
                        and HEADER_SECOND_HALF.match(s)):
                    while kept and kept[-1].strip() != prev[1]:
                        kept.pop()
                    if kept:
                        kept.pop()
                    prev = ["", prev[0]]
                    removed += 1
                    continue
            kept.append(line)
            if s:
                prev = [prev[1], s]
        rest = "\n".join(kept)

        def count_words(s):
            return len(TAMIL_WORD.findall(s)) + len(re.findall(r"[A-Za-z]+", s))
        baseline = count_words(head) + count_words(rest)

        rest, joins = join_lines(rest)
        new_text = head.rstrip("\n") + "\n\n" + rest

        fixed = 0
        for pattern, correct in word_patterns:
            new_text, n = pattern.subn(correct, new_text)
            fixed += n

        old_words = count_words(text)
        new_words = count_words(new_text)
        warning = ""
        if baseline and new_words != baseline:
            warning = "  <-- WARNING: word count changed unexpectedly, check this file"

        with open(os.path.join(OUTPUT_DIR, f), "w", encoding="utf-8") as fh:
            fh.write(before + new_text + after)
        print(f"{f}: {joins} lines joined, {removed} header lines removed, "
              f"{fixed} words corrected, words {old_words} -> {new_words}{warning}")

    print(f"\nDone. Cleaned copies are in {OUTPUT_DIR}/ - corrected/ was not changed.")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "scan":
        scan()
    elif mode == "apply":
        apply()
    else:
        print("Usage: python cleanup.py scan   (then review the CSVs)")
        print("       python cleanup.py apply")