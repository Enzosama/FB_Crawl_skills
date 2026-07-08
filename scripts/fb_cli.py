#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fb_cli.py — Facebook-specific CLI.

Wraps the portable stealth suite at `/home/enzo/stealth-suite/` for browser
management, and adds Facebook-specific operations (crawl, clean, list).

Usage:
  # Delegate to stealth_cli.py (portable):
  python3 scripts/fb_cli.py open [URL]                  # Browser launcher
  python3 scripts/fb_cli.py status                      # Browser + tab status
  python3 scripts/fb_cli.py navigate <URL>              # Navigate current tab
  python3 scripts/fb_cli.py stealth status              # Anti-bot state
  python3 scripts/fb_cli.py stealth inject              # Inject init script

  # Facebook-specific:
  python3 scripts/fb_cli.py crawl group <GROUP_URL> [N]   # N posts in group (default 10)
  python3 scripts/fb_cli.py crawl post <POST_URL> [N]    # N comments of post (default 100)
  python3 scripts/fb_cli.py crawl page <PAGE_URL> [N]    # N posts from fanpage
  python3 scripts/fb_cli.py crawl deep <POST_URL> --target N   # Deep crawl with iterative load

  python3 scripts/fb_cli.py clean <file.json>           # Normalize raw → clean
  python3 scripts/fb_cli.py list                        # List raw + clean files

Examples:
  python3 scripts/fb_cli.py crawl group https://www.facebook.com/groups/<group-slug> 20
  python3 scripts/fb_cli.py crawl post https://www.facebook.com/share/p/<POST_ID>/ 50
  python3 scripts/fb_cli.py crawl deep https://www.facebook.com/share/p/<POST_ID>/ --target 100
"""
import argparse
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent
STEALTH_SUITE = Path("/home/enzo/stealth-suite/scripts")
DATA_DIR = SCRIPTS_DIR.parent / "data"


def _delegate_to_stealth(args, subcommand: str):
    """Delegate browser/stealth commands to portable stealth_cli.py.

    `subcommand` can be space-separated (e.g. "stealth status") -- will be split.
    """
    cmd = ["python3", str(STEALTH_SUITE / "stealth_cli.py")]
    cmd.extend(subcommand.split())
    if hasattr(args, "url") and args.url:
        cmd.append(args.url)
    if hasattr(args, "chromedriver") and args.chromedriver:
        cmd.extend(["--chromedriver", args.chromedriver])
    if hasattr(args, "backup") and args.backup:
        cmd.append("--backup")
    if hasattr(args, "locale") and args.locale:
        cmd.extend(["--locale", args.locale])
    if hasattr(args, "port") and args.port:
        cmd.extend(["--port", str(args.port)])
    if hasattr(args, "user_data_dir") and args.user_data_dir:
        cmd.extend(["--user-data-dir", args.user_data_dir])
    subprocess.run(cmd)


def cmd_open(args):
    """Open chromium (delegates to stealth_cli.py)."""
    _delegate_to_stealth(args, "open")


def cmd_status(args):
    """Browser + tab status (delegates to stealth_cli.py)."""
    _delegate_to_stealth(args, "status")


def cmd_navigate(args):
    """Navigate current tab (delegates to stealth_cli.py)."""
    _delegate_to_stealth(args, "navigate")


def cmd_stealth_status(args):
    """Stealth state (delegates to stealth_cli.py)."""
    _delegate_to_stealth(args, "stealth status")


def cmd_stealth_patch(args):
    """Patch chromedriver (delegates to stealth_cli.py)."""
    _delegate_to_stealth(args, "stealth patch")


def cmd_stealth_inject(args):
    """Inject stealth init script (delegates to stealth_cli.py)."""
    _delegate_to_stealth(args, "stealth inject")


def cmd_crawl(args):
    """Crawl posts or comments (FB-specific)."""
    kind = args.kind
    url = args.url
    count = args.count

    # Determine which script + build args
    if kind == "group":
        script = SCRIPTS_DIR / "06_crawl_group.py"
        sys.argv = ["06_crawl_group.py", url, str(count)]
    elif kind == "post":
        script = SCRIPTS_DIR / "05_auto_scrape_cdp.py"
        sys.argv = ["05_auto_scrape_cdp.py", url, str(min(count, 30))]
    elif kind == "deep":
        script = SCRIPTS_DIR / "05_auto_scrape_cdp.py"
        target = getattr(args, "target", 0) or count
        sys.argv = ["05_auto_scrape_cdp.py", url, "--target", str(target)]
    elif kind == "page":
        script = SCRIPTS_DIR / "06_crawl_group.py"
        sys.argv = ["06_crawl_group.py", url, str(count)]
    else:
        print(f"❌ Unknown kind: {kind}. Use 'group', 'post', 'page', or 'deep'.")
        sys.exit(1)

    # Forward cookie/browser flags if provided
    for flag in ["cookie_file", "cookie_string", "cookie_domain", "browser",
                 "max_rounds", "click_pause"]:
        val = getattr(args, flag, None)
        if val is not None and val != "" and val != 0:
            cli_name = "--" + flag.replace("_", "-")
            if flag == "max_rounds" and val == 50:
                continue  # Skip default
            if flag == "click_pause" and val == 4.0:
                continue  # Skip default
            if flag == "cookie_domain" and val == ".facebook.com":
                continue  # Skip default
            if flag == "browser" and val == "auto":
                continue  # Skip default
            sys.argv.extend([cli_name, str(val)])

    print(f"→ Running: {script.name} {' '.join(sys.argv[1:])}")
    subprocess.run([sys.executable, str(script)] + sys.argv[1:])


def cmd_clean(args):
    """Clean raw file (FB-specific)."""
    script = SCRIPTS_DIR / "04_clean_data.py"
    file_path = Path(args.file)
    if not file_path.is_absolute():
        file_path = SCRIPTS_DIR.parent / file_path
    if not file_path.exists():
        print(f"❌ File not found: {file_path}")
        sys.exit(1)
    subprocess.run([sys.executable, str(script), str(file_path)])


def cmd_list(args):
    """List posts/folders + raw + clean files (new folder structure)."""
    sys.path.insert(0, str(SCRIPTS_DIR))
    from _data_paths import POSTS_DIR, TESTS_DIR, ARCHIVE_DIR, list_posts

    posts = list_posts()
    print(f"=== Posts ({len(posts)}) ===")
    for p in posts:
        slug = p['slug']
        comments = p.get('comments_count', '?')
        n_files = len(p.get('files', {}))
        print(f"  {slug:60s} {comments} comments, {n_files} files")

    print(f"\n=== Tests ===")
    if TESTS_DIR.exists():
        for d in sorted(TESTS_DIR.iterdir()):
            if d.is_dir():
                files = list(d.iterdir())
                print(f"  {d.name}/ ({len(files)} files)")
                for f in files[:5]:
                    print(f"    {f.name}")

    print(f"\n=== Loose files in data/ root ===")
    for f in sorted(DATA_DIR.iterdir()):
        if f.is_file():
            print(f"  {f.name} ({f.stat().st_size} bytes)")


def main():
    parser = argparse.ArgumentParser(
        description="FB CLI — Facebook-specific wrapper (delegates browser ops to stealth_cli.py)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # open
    p = sub.add_parser("open", help="Open Chromium browser")
    p.add_argument("url", nargs="?", help="Default URL (FB login)")
    p.set_defaults(func=cmd_open)

    # status
    p = sub.add_parser("status", help="Browser + tab status")
    p.set_defaults(func=cmd_status)

    # navigate
    p = sub.add_parser("navigate", help="Navigate current tab to URL")
    p.add_argument("url", help="URL to navigate")
    p.set_defaults(func=cmd_navigate)

    # crawl (FB-specific)
    p = sub.add_parser("crawl", help="Crawl posts or comments")
    p.add_argument("kind", choices=["group", "post", "page", "deep"],
                   help="group/post/page/deep — see docstring")
    p.add_argument("url", help="Group/Post URL")
    p.add_argument("count", type=int, nargs="?", default=10,
                   help="Count (default: 10)")
    p.add_argument("--target", type=int, default=0,
                   help="Target comment count for deep mode warning")
    p.add_argument("--cookie-file", default="",
                   help="Path to Netscape/JSON cookie file (injected via CDP)")
    p.add_argument("--cookie-string", default="",
                   help="Raw cookie string (e.g. 'c_user=123; xs=abc')")
    p.add_argument("--cookie-domain", default=".facebook.com",
                   help="Cookie domain (default: .facebook.com)")
    p.add_argument("--browser", default="auto",
                   help="Browser: auto|chromium|google-chrome|brave|edge (default: auto)")
    p.add_argument("--max-rounds", type=int, default=50,
                   help="Max click-loop rounds (default 50)")
    p.add_argument("--click-pause", type=float, default=4.0,
                   help="Seconds between click rounds (default 4.0)")
    p.set_defaults(func=cmd_crawl)

    # clean (FB-specific)
    p = sub.add_parser("clean", help="Clean raw file")
    p.add_argument("file", help="Path to raw .json file")
    p.set_defaults(func=cmd_clean)

    # list (FB-specific)
    p = sub.add_parser("list", help="List raw + clean files")
    p.set_defaults(func=cmd_list)

    # stealth (delegate to stealth_cli.py)
    p_stealth = sub.add_parser("stealth", help="Anti-bot / stealth (delegates to stealth_cli.py)")
    p_stealth_sub = p_stealth.add_subparsers(dest="stealth_cmd", required=True)

    p_status = p_stealth_sub.add_parser("status", help="Report current stealth state")
    p_status.set_defaults(func=cmd_stealth_status)

    p_patch = p_stealth_sub.add_parser("patch", help="Patch a chromedriver binary")
    p_patch.add_argument("--chromedriver", required=True)
    p_patch.add_argument("--backup", action="store_true")
    p_patch.set_defaults(func=cmd_stealth_patch)

    p_inject = p_stealth_sub.add_parser("inject", help="Inject stealth init script via CDP")
    p_inject.add_argument("--locale", default="vi-VN")
    p_inject.set_defaults(func=cmd_stealth_inject)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()