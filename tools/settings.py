#!/usr/bin/env python3
"""Keep settings declared, documented and in sync with the code.

  python3 tools/settings.py check   every key the code reads is declared in a settings.toml
                                    (the app's own, or sdk/settings.toml), and the generated
                                    files below are current. Exit 1 otherwise. CI runs this.
  python3 tools/settings.py gen     rewrite settings.example and docs/settings.md from the
                                    settings.toml files

An app declares what it reads in <app>/settings.toml:

  [settings.HOME_URL]
  about = "Home Assistant address, used away from home"   (required)
  example = "https://ha.example.com"                      (placeholder, optional)
  default = "1"                                           (what the code uses when unset)
  choices = ["0", "1"]                                    (optional)

  [secrets.ha-token]
  about = "Long-lived access token"
"""
import os
import re
import sys
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Apps whose settings files are still being written by their owners: reported, not failed.
PENDING = set()
# Runtime switches for testing, not user settings.
RUNTIME = {"HEADLESS", "KEYS", "SHOT", "FAKE", "REAL", "TIMEOUT", "NO_NET", "CONF_DIR", "NAME", "DEBUG",
           "PRIVATE_PATTERNS", "SITE_AGENTS", "SECRET_"}
SKIP_DIRS = {".git", ".github", "__pycache__", "third_party", "node_modules", "docs", "tools"}

USES = [
    re.compile(r"""\b(?:cp0\.|cp0conf\.)?_?setting\(\s*["']([A-Za-z][A-Za-z0-9_]*)["']"""),
    re.compile(r"""\b[A-Z_]*_KEY\s*=\s*["']([A-Z][A-Z0-9_]+)["']"""),
    re.compile(r"""\bcp0conf get ([A-Za-z][A-Za-z0-9_]*)"""),
    re.compile(r"""s/\^([A-Z][A-Z0-9_]+)=//p"""),
]
PREFIX = re.compile(r"""["']([A-Z][A-Z0-9]*_)["']\s*\+\s*name\b""")
LOCATION = re.compile(r"""cp0\.location\(([^)]*)\)""")
SECRET = re.compile(r"""\b(?:cp0\.|cp0conf\.)secret(?:_file|_where)?\(\s*["']([^"']+)["']""")


def schema(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        d = tomllib.load(f)
    return {"settings": d.get("settings", {}), "secrets": d.get("secrets", {})}


def apps():
    for n in sorted(os.listdir(ROOT)):
        d = os.path.join(ROOT, n)
        if os.path.isdir(d) and n not in SKIP_DIRS and not n.startswith("."):
            yield n, d


def source_files(d):
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
        for fn in files:
            p = os.path.join(root, fn)
            if fn.endswith((".py", ".sh", ".ts")) or ("." not in fn and _is_script(p)):
                yield p


def _is_script(p):
    try:
        with open(p, "rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return False


def used_keys(d):
    """{key: "setting"|"secret"} read anywhere under d."""
    out = {}
    texts = []
    for p in source_files(d):
        try:
            texts.append(open(p, encoding="utf-8").read())
        except (OSError, UnicodeDecodeError):
            continue
    # A helper like  def setting(name): return cp0.setting("WARDRIVE_" + name)
    # means setting("BLE") anywhere in this app reads WARDRIVE_BLE.
    prefixes = sorted(set(sum((PREFIX.findall(t) for t in texts), [])) - {"CP0_"})
    for text in texts:
        for rx in USES:
            for k in rx.findall(text):
                if k in RUNTIME or k.endswith("_"):            # "FINDCAM_" + key: built names
                    continue
                if prefixes and rx is USES[0] and not any(k.startswith(p) for p in prefixes):
                    for p in prefixes:
                        out.setdefault(p + k, "setting")
                    continue
                out.setdefault(k, "setting")
        for args in LOCATION.findall(text):
            out.setdefault("LOCATION", "setting")
            for k in re.findall(r"""["']([A-Z][A-Z0-9_]+)["']""", args):
                if k not in RUNTIME:
                    out.setdefault(k, "setting")
        for k in SECRET.findall(text):
            if k not in RUNTIME:
                out[k] = "secret"
    return out


def load_all():
    shared = schema(os.path.join(ROOT, "sdk", "settings.toml")) or {"settings": {}, "secrets": {}}
    per_app = {}
    for n, d in apps():
        if n == "sdk":
            continue
        s = schema(os.path.join(d, "settings.toml"))
        if s:
            per_app[n] = s
    return shared, per_app


# ---------------------------------------------------------------- generated files
EXAMPLE_HEAD = """\
# ~/.config/cp0/settings: your setup, one NAME=value per line. Generated from the
# apps' settings.toml files by tools/settings.py; don't edit the copy in the repo.
#
# Every line is optional: an app whose setting is missing shows a setup screen or
# runs without that feature. Values are looked up in this order:
#   1. the environment as CP0_NAME (handy for tests: CP0_HOME_URL=... cp0-app test home)
#   2. ~/.config/cp0/settings (this file)
#   3. ~/.config/cp0/settings.d/*.conf (layers, e.g. a private profile's file)
# `cp0-app settings NAME` shows what an app reads and where each value came from;
# `cp0-app set KEY value` edits this file for you.
#
# Tokens and passwords never go here: `cp0-secret set NAME` (typed on the device)
# or a file at ~/.config/cp0/tokens/NAME.
"""


def _example_block(title, s):
    lines = ["", "# " + "-" * 66 + " " + title]
    for k, info in s["settings"].items():
        lines.append("# " + info.get("about", ""))
        if info.get("choices"):
            lines.append("#   one of: " + ", ".join(info["choices"]))
        val = info.get("example", info.get("default", ""))
        lines.append("#%s=%s" % (k, val))
    for k, info in s["secrets"].items():
        lines.append("# secret %s: %s (cp0-secret set %s)" % (k, info.get("about", ""), k))
    return lines


def gen_example(shared, per_app):
    out = [EXAMPLE_HEAD.rstrip("\n")]
    out += _example_block("shared", shared)
    for n, s in per_app.items():
        out += _example_block(n, s)
    return "\n".join(out) + "\n"


def _md_cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def gen_doc(shared, per_app):
    out = ["# Settings", "",
           "Generated by `tools/settings.py gen` from each app's `settings.toml`; edit those, not this.", "",
           "Apps read settings with `cp0.setting(\"NAME\")` and secrets with `cp0.secret(\"NAME\")` (Python),",
           "or `python3 -m cp0conf get NAME` (shell). Nothing here is tied to doodad: the lookup is in the SDK,",
           "so an app installed on stock M5 firmware or Gh0st reads the same files.", "",
           "| order | settings come from | secrets come from |", "|---|---|---|",
           "| 1 | environment `CP0_NAME` | `~/.config/cp0/secrets` (`cp0-secret set NAME`) |",
           "| 2 | `~/.config/cp0/settings` | `~/.config/cp0/tokens/NAME` |",
           "| 3 | `~/.config/cp0/settings.d/*.conf`, in name order | `~/.config/homelab/NAME` (older installs) |", "",
           "On the device: `cp0-app settings [APP]` shows what's set and where it came from,",
           "`cp0-app set KEY value` / `cp0-app unset KEY` edit your file.", "",
           "**Writing an app:** declare every key you read in `<app>/settings.toml` (format in",
           "`tools/settings.py`). CI fails when code reads an undeclared key. Never hardcode a host,",
           "account or person; read a setting and turn the feature off when it's missing.", ""]

    def table(title, s):
        if not s["settings"] and not s["secrets"]:
            return []
        rows = ["## " + title, "", "| name | what | example / default |", "|---|---|---|"]
        for k, i in s["settings"].items():
            ex = i.get("example", "")
            if "default" in i:
                ex = (ex + " " if ex else "") + "(default `%s`)" % i["default"]
            elif ex:
                ex = "`%s`" % ex
            if i.get("choices"):
                ex += " one of " + ", ".join("`%s`" % c for c in i["choices"])
            rows.append("| `%s` | %s | %s |" % (k, _md_cell(i.get("about", "")), _md_cell(ex)))
        for k, i in s["secrets"].items():
            rows.append("| `%s` (secret) | %s | `cp0-secret set %s` |" % (k, _md_cell(i.get("about", "")), k))
        return rows + [""]

    out += table("Shared (sdk/settings.toml)", shared)
    for n, s in per_app.items():
        out += table(n, s)
    if PENDING:
        out += ["Not listed yet: " + ", ".join(sorted(PENDING)) + " (their settings files are pending).", ""]
    return "\n".join(out)


TARGETS = {"settings.example": gen_example, "docs/settings.md": gen_doc}


def cmd_gen():
    shared, per_app = load_all()
    for rel, fn in TARGETS.items():
        with open(os.path.join(ROOT, rel), "w") as f:
            f.write(fn(shared, per_app))
        print("wrote", rel)


def cmd_check():
    shared, per_app = load_all()
    problems, notes = [], []
    for n, s in [("shared", shared)] + list(per_app.items()):
        for kind in ("settings", "secrets"):
            for k, info in s[kind].items():
                if not isinstance(info, dict) or not info.get("about"):
                    problems.append("%s: %s has no 'about'" % (n, k))
    # Keys are one namespace: an app may read a key another app (or the SDK) declares.
    # But the kind must match: a secret declared as a setting would invite a token in
    # ~/.config/cp0/settings (and `cp0-app set` would accept it).
    everything = [shared] + list(per_app.values())
    declared = {"setting": {k for s in everything for k in s["settings"]},
                "secret": {k for s in everything for k in s["secrets"]}}
    for n, d in apps():
        if n in PENDING:
            continue
        where = "sdk/settings.toml" if n == "sdk" else "%s/settings.toml" % n
        for k, kind in sorted(used_keys(d).items()):
            if k in declared[kind]:
                continue
            other = "secret" if kind == "setting" else "setting"
            if k in declared[other]:
                problems.append("%s reads %s as a %s, but it is declared as a %s (fix %s)" % (n, k, kind, other, where))
            else:
                problems.append("%s reads %s, but no settings.toml declares it (add it to %s)" % (n, k, where))
    for rel, fn in TARGETS.items():
        try:
            current = open(os.path.join(ROOT, rel)).read()
        except OSError:
            current = ""
        if current != fn(shared, per_app):
            problems.append("%s is out of date: python3 tools/settings.py gen" % rel)
    if PENDING:
        notes.append("not checked yet: " + " ".join(sorted(PENDING)))
    for p in problems:
        print("settings: " + p)
    for x in notes:
        print("settings: note: " + x)
    total = sum(len(s["settings"]) + len(s["secrets"]) for s in [shared] + list(per_app.values()))
    print("settings: %s (%d declared in %d files)" % ("FAIL" if problems else "ok", total, len(per_app) + 1))
    return 1 if problems else 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "gen":
        cmd_gen()
    elif cmd == "check":
        sys.exit(cmd_check())
    else:
        print(__doc__)
        sys.exit(2)
