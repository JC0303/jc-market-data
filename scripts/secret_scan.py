"""Find API keys, tokens and passwords before they can become public.

JC's rule (2026-11-28): never leave an API key public. This scanner is used two ways:
  * scripts/check_public.py calls find_secrets() on every file before any commit
    to this PUBLIC repository, so an automated job can never publish a key here;
  * the daily Claude check runs it over every clone:
        python3 scripts/secret_scan.py <repo dir> [<repo dir> ...]
    Exit code 0 = clean, 1 = possible key found. The secret itself is never printed.

Keys that have no recognisable shape (FRED, Tiingo) are caught by value: when a
workflow passes the real secret in an environment variable listed in SECRET_ENV,
any file containing that exact value is flagged.
"""
import os
import pathlib
import re
import subprocess
import sys

PATTERNS = [
    ("AWS access key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("GitHub token", r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}"),
    ("GitHub fine-grained token", r"\bgithub_pat_[A-Za-z0-9_]{50,}"),
    ("Anthropic or OpenAI key", r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}"),
    ("Google API key", r"\bAIza[0-9A-Za-z_-]{35}"),
    ("Google OAuth client secret", r"\bGOCSPX-[A-Za-z0-9_-]{20,}"),
    ("Google service-account key", r'"private_key_id"\s*:\s*"[0-9a-f]{20,}"'),
    ("Slack token", r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    ("Stripe live key", r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}"),
    ("Private key", r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY"),
    ("Amazon LWA refresh token", r"Atzr\|[A-Za-z0-9_\-]{20,}"),
    ("Amazon LWA client secret", r"\bamzn1\.oa2-cs\.v1\.[A-Za-z0-9]{20,}"),
    ("JWT / Supabase key", r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ("GitLab token", r"\bglpat-[A-Za-z0-9_-]{20,}"),
    ("Hugging Face token", r"\bhf_[A-Za-z0-9]{30,}"),
    ("npm token", r"\bnpm_[A-Za-z0-9]{36}"),
    ("Notion token", r"\b(?:ntn_|secret_)[A-Za-z0-9]{40,}"),
    ("Slack app token", r"\bxapp-[A-Za-z0-9-]{20,}"),
    ("Slack webhook", r"hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]{20,}"),
    ("bearer token", r"\b[Bb]earer\s+(?=[A-Za-z0-9._-]*\d)[A-Za-z0-9._-]{24,}"),
    ("Telegram bot token", r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}"),
]
COMPILED = [(name, re.compile(rx)) for name, rx in PATTERNS]

# key = "long literal value" in code or config. The name may carry a prefix: a word
# boundary does not exist after an underscore, so FRED_API_KEY and TIINGO_TOKEN, the
# two keys this project really has, used to pass (stress test 2026-12-22).
_KEY_NAME = (r"""(?i)(?<![A-Za-z0-9])(?:api[_-]?key|apikey|secret[_-]?access[_-]?key|secret|client[_-]?secret"""
             r"""|access[_-]?token|refresh[_-]?token|auth[_-]?token|token|password|passwd)\b["']?\s*[:=]\s*""")
ASSIGNMENT = re.compile(_KEY_NAME + r"""["']([^"'\s]{16,})["']""")
# Without quotes (.env style, YAML, ?api_key= in a URL): one unbroken run holding both letters and digits.
BARE = re.compile(_KEY_NAME + r"""(?=[A-Za-z0-9_+/-]*[0-9])(?=[A-Za-z0-9_+/-]*[A-Za-z])([A-Za-z0-9_+/-]{20,}=*)(?=$|[\s&"',;)<])""")
# Every name above contains one of these; checking first keeps the 1 GB trial repository quick to scan.
KEY_WORDS = ("api_key", "api-key", "apikey", "secret", "token", "password", "passwd")
# Values that are clearly not real secrets. "test" only as a word of its own: a real key can contain the letters.
HARMLESS = re.compile(r"(?i)fixture|example|placeholder|dummy|sample|changeme|your[_-]|<|\$\{|env\(|xxxx|\*\*\*\*"
                      r"|(?<![A-Za-z0-9])test(?![A-Za-z0-9])")

SECRET_ENV = ("FRED_API_KEY", "TIINGO_TOKEN", "SEC_UA")
ENV_FILE = re.compile(r"(^|/)\.env(\.[^/]*)?$")
ENV_OK = re.compile(r"(^|/)\.env\.(example|sample|template)$")
MAX_BYTES = 100 * 1024 * 1024        # GitHub refuses anything larger


def _known_values():
    vals = []
    for name in SECRET_ENV:
        v = (os.environ.get(name) or "").strip()
        if len(v) >= 8:
            vals.append((name, v))
    return vals


def find_secrets(text, known=None):
    """Return a list of (line_number, kind) for every possible secret in text."""
    known = _known_values() if known is None else known
    hits = []
    for no, line in enumerate(text.splitlines(), 1):
        for name, rx in COMPILED:
            if rx.search(line):
                hits.append((no, name))
        low = line.lower()
        if any(w in low for w in KEY_WORDS) and any(
                not HARMLESS.search(m.group(1)) for rx in (ASSIGNMENT, BARE) for m in rx.finditer(line)):
            hits.append((no, "hard-coded secret value"))
        for env_name, value in known:
            if value in line:
                hits.append((no, f"real value of {env_name}"))
    return hits


def check_path(rel):
    """Problems that come from the file name alone (a committed .env file)."""
    if ENV_FILE.search(rel) and not ENV_OK.search(rel):
        return ["committed .env file (keep it in .gitignore)"]
    return []


def _files(root):
    """Tracked files and new ones that `git add` would pick up. Only tracked files were listed
    until 2027-01-02, so a new file holding a key was called clean just before it was pushed."""
    root = pathlib.Path(root)
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, check=True)
        names = sorted({os.fsdecode(n) for n in out.stdout.split(b"\0") if n})
        return [(n, root / n) for n in names]
    except (OSError, subprocess.CalledProcessError):
        return [(p.relative_to(root).as_posix(), p) for p in root.rglob("*")
                if p.is_file() and ".git" not in p.parts]


def scan_repo(root):
    """Every problem in one repo. Nothing to scan is itself a problem: a mistyped
    path used to print "clean" (review 2026-12-22)."""
    found = []
    known = _known_values()
    files = _files(root) if pathlib.Path(root).is_dir() else []
    if not files:
        return ["NOT SCANNED: folder missing or no files in it"]
    for rel, path in files:
        for msg in check_path(rel):
            found.append(f"{rel}: {msg}")
        try:
            if path.is_dir():                 # git lists a repository inside this one as a folder
                found.append(f"{rel}: NOT SCANNED, a repository of its own; scan it separately")
                continue
            if not path.is_file():
                continue                      # deleted here
            if path.stat().st_size > MAX_BYTES:
                found.append(f"{rel}: NOT SCANNED, over {MAX_BYTES // 1024 ** 2} MB")
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            found.append(f"{rel}: NOT SCANNED ({type(exc).__name__})")
            continue
        for no, kind in find_secrets(text, known):
            found.append(f"{rel}:{no}: possible {kind}")
    return found


if __name__ == "__main__":
    roots = sys.argv[1:] or ["."]
    bad = 0
    for r in roots:
        problems = scan_repo(r)
        bad += len(problems)
        for p in problems:
            print(f"LEAK {pathlib.Path(r).name}/{p}")
        print(f"{pathlib.Path(r).resolve().name}: {'clean' if not problems else f'{len(problems)} problem(s)'}")
    sys.exit(1 if bad else 0)
