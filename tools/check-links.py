#!/usr/bin/env python3
"""Static internal-link checker for tacoda.github.io.

Scans every index.html on the site (root index.html, 404.html, and each
essay directory's index.html), extracts href/src attribute values, and
resolves each target against the repo root — the site deploys at its
domain root, so "/factory/" means <repo>/factory/index.html (or the
directory itself).

Skipped, by design:
  - external URLs (any URI scheme: http, https, mailto, tel, data, ...)
  - fragment-only links ("#...")
  - JavaScript template text (values containing "${", e.g. "${p.href}")

Note: this is a *static file* checker. Two classes of link targets
are real in production but backed by no file in this tree, so the run
convention permits them explicitly with --allow:

  - SPA client-side routes: index.html serves /resources, /about and
    /projects in the browser (in production the 404.html bounce makes
    them reachable); no such files exist here.
  - Sibling GitHub Pages project sites: /ghola/, /gauge/
    and /open-refinery/ are published from separate repos under
    tacoda.github.io/<repo>/ (likewise /sigma/, /caml/, /otto/, /reins/
    when the homepage JS advertises them), so they live outside this
    tree.

Usage (run convention; after a Hugo build the pages live in public/):
    python3 tools/check-links.py --root public \
        --allow /resources --allow /about --allow /projects \
        --allow /ghola/ --allow /gauge/ \
        --allow /open-refinery/

An --allow entry is a site-root URL path matched exactly against
resolved link targets ("/ghola/" matches "/ghola/" but not "/ghola"
or "/ghola/x"). Allowed targets are listed in a separate section of
the output and never affect the exit code.

Exits 0 when every internal link is resolved or explicitly allowed,
1 with a per-page list otherwise. Python 3 stdlib only.
"""

import argparse
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent

# Any value with a URI scheme (mailto:, https:, tel:, data:, ...) is external.
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


class LinkCollector(HTMLParser):
    """Collects href/src attribute values from a single HTML document."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.values = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ("href", "src") and value is not None:
                self.values.append(value)

    # Self-closing tags (img src=..., link href=...) arrive here in XHTML.
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def extract_values(html_path):
    """Return all href/src values in the file, in document order."""
    parser = LinkCollector()
    parser.feed(html_path.read_text(encoding="utf-8", errors="replace"))
    return parser.values


def is_checkable(value):
    """True if a value is an internal, non-template link worth resolving."""
    value = value.strip()
    if not value or value.startswith("#"):
        return False  # empty or fragment-only
    if "${" in value:
        return False  # JS template text, e.g. ${p.href}
    if SCHEME_RE.match(value):
        return False  # external (http, https, mailto, tel, data, ...)
    return True


def target_exists(url_path, site_root):
    """Does a site-root-relative URL path resolve to a real file?

    "/factory/"    -> <site_root>/factory/index.html or the directory itself
    "/favicon.ico" -> <site_root>/favicon.ico
    "/foo"         -> <site_root>/foo, or <site_root>/foo/index.html
    "/"            -> <site_root>/index.html
    """
    target = site_root / url_path.lstrip("/")
    if url_path.endswith("/"):
        return (target / "index.html").is_file() or target.is_dir()
    return target.is_file() or (target / "index.html").is_file()


def check_page(page_path, allowed, site_root):
    """Return ({broken_target: count}, {allowed_target: count}) for a page."""
    page_url = "/" + page_path.relative_to(site_root).as_posix()
    broken = {}
    permitted = {}
    for value in extract_values(page_path):
        if not is_checkable(value):
            continue
        absolute = urljoin(page_url, value.strip())
        parts = urlsplit(absolute)
        if parts.scheme or parts.netloc:  # became external after join
            continue
        url_path = parts.path or "/"
        if target_exists(url_path, site_root):
            continue
        bucket = permitted if url_path in allowed else broken
        bucket[url_path] = bucket.get(url_path, 0) + 1
    return broken, permitted


def main():
    parser = argparse.ArgumentParser(
        description="Check internal links against the site tree.")
    parser.add_argument(
        "--allow", action="append", default=[], metavar="PATH",
        help="site-root URL path treated as accounted for even though no "
             "file backs it (repeatable; matched exactly)")
    parser.add_argument(
        "--root", default=None, metavar="DIR",
        help="site tree to check (default: repo root; use --root public "
             "after a Hugo build)")
    args = parser.parse_args()
    allowed = frozenset(args.allow)
    site_root = Path(args.root).resolve() if args.root else REPO_ROOT

    pages = sorted(p for p in site_root.rglob("*.html") if p.is_file())
    if not pages:
        print("check-links: no HTML pages found under", site_root, file=sys.stderr)
        return 2

    broken_pages = []  # (page_rel, {target: count})
    broken_by_target = {}  # target -> (occurrences, pages)
    allowed_by_target = {}  # target -> (occurrences, pages)
    for page in pages:
        rel = page.relative_to(site_root).as_posix()
        broken, permitted = check_page(page, allowed, site_root)
        if broken:
            broken_pages.append((rel, broken))
            print(rel)
            for target, count in sorted(broken.items()):
                print(f"  {target}  (x{count})")
        for counts, aggregate in ((broken, broken_by_target),
                                  (permitted, allowed_by_target)):
            for target, count in counts.items():
                occs, pages_with = aggregate.setdefault(target, (0, set()))
                aggregate[target] = (occs + count, pages_with | {rel})

    if broken_pages:
        total_refs = sum(sum(counts.values()) for _, counts in broken_pages)
        print()
        print(f"Broken internal links: {total_refs} occurrences of "
              f"{len(broken_by_target)} targets across {len(broken_pages)} "
              f"pages ({len(pages)} scanned).")
        print("By target:")
        for target, (occs, pages_with) in sorted(broken_by_target.items()):
            print(f"  {target}  {occs} refs from {len(pages_with)} pages")
        exit_code = 1
    else:
        print(f"OK: {len(pages)} pages scanned, no broken internal links.")
        exit_code = 0

    # Allowed targets: reported in their own section, never affecting exit.
    unused = sorted(a for a in allowed if a not in allowed_by_target)
    if allowed_by_target or unused:
        occ_total = sum(occs for occs, _ in allowed_by_target.values())
        page_total = len({p for _, (_, ps) in allowed_by_target.items()
                          for p in ps})
        print()
        print(f"Allowed internal links: {occ_total} occurrences of "
              f"{len(allowed_by_target)} targets across {page_total} pages.")
        print("By target:")
        for target, (occs, pages_with) in sorted(allowed_by_target.items()):
            print(f"  {target}  {occs} refs from {len(pages_with)} pages")
        for target in unused:
            print(f"  {target}  0 refs (allowed but never referenced)")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
