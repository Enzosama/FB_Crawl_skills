"""
Auto-scrape Facebook post comments qua Chrome DevTools Protocol (CDP).

Approach:
  - Connect to existing Chromium via CDP (port 9222)
  - Reuse already-logged-in session (cookies từ user data dir)
  - Navigate current tab tới post URL
  - Scroll để load comments
  - Extract comments bằng JS evaluation qua CDP
  - Save raw JSON
  - Write run manifest + checkpoint (see scripts/_run_manifest.py)

Không cần Playwright/Selenium — chỉ dùng websocket-client + curl.
"""
import asyncio
import json
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).parent))
from _run_manifest import RunManifest, manifest_path, checkpoint_path  # noqa: E402

try:
    import websockets
except ImportError:
    print("ERROR: pip install websockets")
    sys.exit(1)


CDP_HTTP = "http://127.0.0.1:9222"
DATA_DIR = Path("/home/enzo/Documents/Facebook/data")
DATA_DIR.mkdir(exist_ok=True)


async def cdp_send(ws, method: str, params: dict = None, msg_id: int = 1):
    """Send CDP command and wait for response."""
    msg = {"id": msg_id, "method": method, "params": params or {}}
    await ws.send(json.dumps(msg))
    while True:
        resp = json.loads(await ws.recv())
        if resp.get("id") == msg_id:
            if "error" in resp:
                raise RuntimeError(f"CDP error: {resp['error']}")
            return resp.get("result", {})
        # Skip events


async def navigate_and_scrape(post_url: str, max_scrolls: int = 5, target: int = 0,
                             max_rounds: int = 50, click_pause: float = 4.0,
                             sort_all: bool = True, include_images: bool = True,
                             cookie_file: Optional[str] = None,
                             cookie_string: Optional[str] = None,
                             cookie_domain: str = ".facebook.com",
                             manifest: Optional[RunManifest] = None):
    """Navigate tab tới post URL, scroll, extract comments.

    cookie_file / cookie_string: optional auth via cookies (injected via CDP).
    If neither provided, assumes browser already has logged-in session.
    manifest: optional RunManifest for audit + resume. If None, creates one.
    """
    # Pre-resolve post folder so checkpoint paths work throughout the function
    from _data_paths import post_dir as _post_dir, sanitize_url as _sanitize_url
    _post_folder = _post_dir(post_url)
    if manifest is None:
        manifest = RunManifest(
            _post_folder,
            script="05_auto_scrape_cdp.py",
            input_url=post_url,
            input_args={
                "target": target, "max_rounds": max_rounds,
                "click_pause": click_pause, "sort_all": sort_all,
                "include_images": include_images,
            },
        )

    # Cookie injection (if provided)
    if cookie_file or cookie_string:
        # Need to do this BEFORE finding the tab (so we can use the WS to inject)
        pass  # Handled below after we get the WS

    # Get list of pages
    with urllib.request.urlopen(f"{CDP_HTTP}/json") as r:
        pages = json.loads(r.read())

    # Find main FB page (type=page, không phải iframe/worker)
    main_page = None
    for p in pages:
        if p.get("type") == "page" and "facebook.com" in p.get("url", ""):
            main_page = p
            break

    if not main_page:
        print("❌ Không tìm thấy tab Facebook. Đảm bảo đã mở browser và login.")
        return None

    ws_url = main_page["webSocketDebuggerUrl"]
    current_url = main_page["url"]
    print(f"✓ Connected to tab: {current_url}")

    async with websockets.connect(ws_url, max_size=50 * 1024 * 1024) as ws:
        msg_id = 0

        def next_id():
            nonlocal msg_id
            msg_id += 1
            return msg_id

        # 0.5 Inject cookies (if provided)
        if cookie_file or cookie_string:
            from _browser import parse_cookie_file, parse_cookie_string, inject_cookies
            try:
                if cookie_file:
                    cookies = parse_cookie_file(cookie_file)
                    print(f"\n→ Injecting {len(cookies)} cookies from file: {cookie_file}")
                else:
                    cookies = parse_cookie_string(cookie_string, domain=cookie_domain)
                    print(f"\n→ Injecting {len(cookies)} cookies from string (domain: {cookie_domain})")
                # Navigate to a neutral page first to be able to set cookies
                await cdp_send(ws, "Page.navigate",
                               {"url": "https://www.facebook.com/"},
                               msg_id=next_id())
                await asyncio.sleep(2)
                # Now inject cookies
                success = await inject_cookies(ws, cookies, default_domain=cookie_domain)
                print(f"  ✓ Injected {success}/{len(cookies)} cookies")
            except Exception as e:
                print(f"  ⚠ Cookie injection failed: {e}")

        # 1. Navigate tới post URL
        print(f"\n→ Navigate to: {post_url}")
        await cdp_send(ws, "Page.enable", msg_id=next_id())
        await cdp_send(ws, "Page.navigate",
                       {"url": post_url},
                       msg_id=next_id())

        # Đợi page load
        await asyncio.sleep(8)
        print("✓ Page loaded")

        # 1.5 Switch sort to "All comments" (FB default is "Most relevant" — caps at ~60)
        # FB renders "Most relevant" + "Newest" + "All comments" options in a menuitem dropdown.
        # Trigger is a span with current sort name + chevron SVG.
        # Menuitem has format "All commentsShow all comments, including potential spam."
        manifest.stage("navigate", meta={"url": post_url})
        manifest.start()
        if sort_all:
            manifest.stage("sort_switch")
            print("\n→ Switching comment sort to 'All comments'...")
            sort_switch_js = """
            (async () => {
                const trigger = Array.from(document.querySelectorAll('span')).find(s => {
                    const t = (s.textContent || '').trim();
                    return /^(most relevant|all comments|newest)$/i.test(t) && s.querySelector('svg');
                });
                if (!trigger) return 'NO_TRIGGER';
                trigger.click();
                // Wait for menu to render
                await new Promise(r => setTimeout(r, 800));
                for (const el of document.querySelectorAll('[role="menuitem"]')) {
                    const t = (el.textContent || '').trim();
                    // Match "All comments" prefix (NOT exact — menuitems include subtitle)
                    if (t.startsWith('All comments')) {
                        el.click();
                        return 'CLICKED: ' + t.substring(0, 60);
                    }
                }
                return 'MENU_NOT_FOUND';
            })()
            """
            res = await cdp_send(ws, "Runtime.evaluate",
                                 {"expression": sort_switch_js, "awaitPromise": True, "returnByValue": True},
                                 msg_id=next_id())
            result = res.get("result", {}).get("value", "?")
            print(f"  Sort switch: {result}")
            # CDP may report "Promise was collected" if awaitPromise=true — the code still runs
            await asyncio.sleep(6)

            # Verify
            res = await cdp_send(ws, "Runtime.evaluate",
                                 {"expression": """(function() {
                                     const span = Array.from(document.querySelectorAll('span')).find(s => {
                                         const t = (s.textContent || '').trim();
                                         return /^(most relevant|all comments|newest)$/i.test(t) && s.querySelector('svg');
                                     });
                                     return span ? span.textContent.trim().substring(0, 30) : 'NONE';
                                 })()""", "returnByValue": True},
                                 msg_id=next_id())
            current_sort = res.get("result", {}).get("value", "?")
            print(f"  Current sort: {current_sort}")
        else:
            print("\n→ Skipping sort switch (sort_all=False)")

        # 2. Click "View N replies" buttons iteratively để expand replies
        manifest.stage("click_loop", meta={"max_rounds": max_rounds})
        print("\n→ Expanding replies (click 'View N replies')...")
        prev_total = 0
        stable_rounds = 0
        # Read checkpoint from previous interrupted run (if any)
        ckpt = RunManifest.load_checkpoint(post_folder) if 'post_folder' in locals() else None
        start_round = 0
        if ckpt and ckpt.phase == "click_loop":
            start_round = ckpt.round
            print(f"  → Resuming click-loop from round {start_round} (previous interrupted run)")
        for round_i in range(start_round, max_rounds):
            # Click all unique "View replies" buttons (track by position)
            # + scroll-into-view first so hidden buttons (width=0) become clickable
            click_js = """
            (function() {
                let clicked = 0;
                const seen = new Set();
                // First: scroll all comment containers into view so nested View buttons render
                document.querySelectorAll('[aria-label^="Comment by "], [aria-label^="Reply by "]').forEach(el => {
                    try { el.scrollIntoView({block: 'nearest'}); } catch(e) {}
                });
                // Then: click all visible + hidden View replies buttons
                document.querySelectorAll('[role="button"]').forEach(el => {
                    const t = (el.textContent || '').trim();
                    if (/^view (all )?(\\d+ )?repl/i.test(t) || /^view more repl/i.test(t) || /^view previous/i.test(t)) {
                        const rect = el.getBoundingClientRect();
                        const key = Math.round(rect.top) + '|' + Math.round(rect.height);
                        // No longer require width > 0 — hidden buttons still clickable via JS
                        if (!seen.has(key)) {
                            seen.add(key);
                            try { el.click(); clicked++; } catch(e) {}
                        }
                    }
                });
                return clicked;
            })();
            """
            res = await cdp_send(ws, "Runtime.evaluate",
                                 {"expression": click_js, "returnByValue": True},
                                 msg_id=next_id())
            clicked = res.get("result", {}).get("value", 0)
            await asyncio.sleep(click_pause if click_pause > 3.5 else 3.5)

            # Count comments in DOM
            count_js = """document.querySelectorAll('[aria-label^="Comment by "], [aria-label^="Reply by "]').length"""
            res = await cdp_send(ws, "Runtime.evaluate",
                                 {"expression": count_js, "returnByValue": True},
                                 msg_id=next_id())
            total = res.get("result", {}).get("value", 0)
            print(f"  Round {round_i+1}: clicked={clicked}, total in DOM={total}")

            # Persist checkpoint every 5 rounds (resume support)
            if (round_i + 1) % 5 == 0 and 'post_folder' in locals():
                checkpoint_path(post_folder).parent.mkdir(parents=True, exist_ok=True)
                RunManifest.checkpoint_path  # type: ignore
                # Write checkpoint directly (avoids needing manifest object inside this loop)
                ckpt_data = {"phase": "click_loop", "round": round_i + 1,
                             "comments_extracted": total, "clicked": clicked}
                cp_path = checkpoint_path(post_folder)
                tmp = cp_path.with_suffix(".json.tmp")
                tmp.write_text(__import__("json").dumps(ckpt_data, ensure_ascii=False),
                               encoding="utf-8")
                tmp.replace(cp_path)

            if total == prev_total and clicked == 0:
                stable_rounds += 1
                if stable_rounds >= 3:
                    print("  Stable, stopping click loop")
                    break
            else:
                stable_rounds = 0
            prev_total = total

        # 3. Extract comments using aria-label selector (catches both Comment by + Reply by)
        manifest.stage("extract", meta={"target": target})
        print(f"\n→ Extracting comments (target: {target})...")

        extract_js = """
        (function() {
            const results = [];
            const seen = new Set();

            // URL patterns for user-uploaded images
            // FB UI assets (static.xx.fbcdn.net/rsrc.php) and emoji sprites are excluded
            const USER_IMG = /scontent\\.[^/]+\\.fbcdn\\.net\\/v\\/t(39|45|51)/;
            const SKIP_IMG = /static\\.xx\\.fbcdn\\.net\\/rsrc|images\\.emoji\\.php|lookaside/i;

            // Find ALL elements with comment/reply aria-label
            const allCandidates = document.querySelectorAll('[aria-label]');
            allCandidates.forEach(el => {
                const al = el.getAttribute('aria-label');
                if (!al || (!al.startsWith('Comment by ') && !al.startsWith('Reply by '))) return;

                const isReply = al.startsWith('Reply by');
                let name = null, timeStr = null;

                if (isReply) {
                    // Format variants:
                    //   "Reply by Tiên Kim to Kin Đẹp Trai's comment 12 hours ago"
                    //   "Reply by Cuong Quach to Đậu Đậu's reply a week ago"
                    const m = al.match(/^Reply by (.+?) to .+?'s (?:comment|reply) (.+)$/);
                    if (m) { name = m[1].trim(); timeStr = m[2].trim(); }
                } else {
                    // "Comment by Kin Đẹp Trai 12 hours ago"
                    const rest = al.replace(/^Comment by /, '');
                    // Match "N units ago" or "a unit ago" or "yesterday" or "just now"
                    const m = rest.match(/^(.+?)((?:\\d+\\s+(?:seconds?|minutes?|hours?|days?|weeks?|months?|years?)\\s+ago|a\\s+(?:second|minute|hour|day|week|month|year)\\s+ago|just\\s+now|yesterday))$/i);
                    if (m) { name = m[1].trim(); timeStr = m[2].trim(); }
                }

                // Walk up to find container with text (the comment container has dir="auto" divs)
                let container = el;
                for (let i = 0; i < 5; i++) {
                    const tdivs = container.querySelectorAll('div[dir="auto"]');
                    if (tdivs.length > 0) break;
                    if (!container.parentElement) break;
                    container = container.parentElement;
                }
                const target = container || el;

                // Get text from dir="auto" divs
                const textDivs = target.querySelectorAll('div[dir="auto"]');
                let text = null;
                for (const div of textDivs) {
                    const t = div.textContent.trim();
                    if (t && t.length >= 2 && t.length < 5000) {
                        text = t;
                        break;
                    }
                }

                // Extract user-uploaded images (filter FB UI assets + emoji sprites)
                let imgData = [];
                let images = [];
                if (INCLUDE_IMAGES) {
                    const seenSrc = new Set();
                    target.querySelectorAll('img').forEach(img => {
                        const src = img.src || '';
                        if (!src.startsWith('https')) return;
                        if (SKIP_IMG.test(src)) return;
                        if (!USER_IMG.test(src)) return;
                        if (seenSrc.has(src)) return;
                        seenSrc.add(src);
                        imgData.push({
                            src: src.split('?')[0],  // strip query params
                            alt: (img.alt || '').substring(0, 200),
                        });
                    });
                    images = imgData.slice(0, 5);
                }

                if (!name) return;
                // Allow image-only comments (no text but has images) — only if INCLUDE_IMAGES
                if (!text && images.length === 0) return;

                // Dedupe by author + text (or image placeholder)
                const key = (isReply ? 'R:' : 'C:') + name + '|' + (text || '[img]').substring(0, 80);
                if (seen.has(key)) return;
                seen.add(key);

                results.push({
                    type: isReply ? 'reply' : 'comment',
                    author: name,
                    time: timeStr,
                    text: text ? text.substring(0, 5000) : null,
                    images: images,
                    scraped_at: new Date().toISOString(),
                    post_url: window.location.href,
                });
            });

            return results;
        })();
        """

        # Wrap extract_js to inject include_images flag at the top
        extract_js_with_flag = f"const INCLUDE_IMAGES = {str(include_images).lower()};\n{extract_js}"
        res = await cdp_send(ws, "Runtime.evaluate",
                             {"expression": extract_js_with_flag, "returnByValue": True},
                             msg_id=next_id())
        comments = res.get("result", {}).get("value", [])

        print(f"✓ Extracted {len(comments)} unique comments")

        # Stats
        comments_n = sum(1 for c in comments if c.get("type") == "comment")
        replies_n = sum(1 for c in comments if c.get("type") == "reply")
        authors = set(c.get("author") for c in comments if c.get("author"))
        print(f"  Top-level: {comments_n} | Replies: {replies_n} | Authors: {len(authors)}")

        if not comments:
            print("\n⚠ 0 comments. Có thể:")
            print("  - Post không có comments")
            print("  - FB DOM đã thay đổi → snippet selector cần update")
            print("  - Tab không phải post (current URL:", current_url, ")")
            return None

        if target and len(comments) < target * 0.8:
            print(f"\n⚠ Got {len(comments)} < target {target}. FB có thể không load hết.")

        # 4. Save raw to post-specific folder
        from _data_paths import post_dir, sanitize_url
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        post_folder = _post_folder  # reuse pre-resolved folder
        # If raw.json exists, save with timestamp suffix (don't overwrite)
        raw_path = post_folder / "raw.json"
        if raw_path.exists():
            raw_path = post_folder / f"raw_{timestamp}.json"
        raw_path.write_text(json.dumps(comments, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        print(f"\n💾 Saved: {raw_path}")
        print(f"  Size: {raw_path.stat().st_size} bytes")
        print(f"  Comments: {len(comments)}")
        print(f"  Post folder: {post_folder}")

        # Record counts + outputs in manifest
        manifest.count("comments", len(comments))
        manifest.count("comments_top_level", comments_n)
        manifest.count("comments_replies", replies_n)
        manifest.count("unique_authors", len(authors))
        manifest.output("raw", raw_path)
        manifest.output("post_url", current_url)

        # Sample
        print(f"\n📋 Sample (first 3):")
        for c in comments[:3]:
            text_preview = (c.get("text") or "[image-only]")[:80].replace("\n", " ")
            print(f"  - [{c.get('type', '?')}] {c.get('author', '?')}: {text_preview}")

        # Finalize manifest with success
        manifest.checkpoint({"phase": "done", "round": round_i + 1,
                             "comments_extracted": len(comments)},
                            persist_every=1)
        manifest.finish(status="success")
        # Clear checkpoint on clean success so next run doesn't resume
        cp = checkpoint_path(post_folder)
        if cp.exists():
            cp.unlink()

        return raw_path


async def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("url", nargs="?", default=None,
                        help="URL post cần crawl (required, e.g. https://www.facebook.com/share/p/POST_ID/)")
    parser.add_argument("max_scrolls", nargs="?", type=int, default=5,
                        help="(deprecated) Kept for backward compat")
    parser.add_argument("--target", type=int, default=0,
                        help="Target comment count for warning if short")
    parser.add_argument("--max-rounds", type=int, default=50,
                        help="Max click-loop rounds (default 50, each ~4s)")
    parser.add_argument("--click-pause", type=float, default=4.0,
                        help="Seconds between click rounds (default 4.0)")
    parser.add_argument("--no-sort-all", action="store_true",
                        help="Skip switching sort to 'All comments' (default: switch)")
    parser.add_argument("--no-images", action="store_true",
                        help="Skip image extraction from comments (default: extract)")
    parser.add_argument("--cookie-file", type=str, default=None,
                        help="Path to Netscape/JSON cookie file (injected via CDP)")
    parser.add_argument("--cookie-string", type=str, default=None,
                        help="Raw cookie string (e.g. 'c_user=123; xs=abc')")
    parser.add_argument("--cookie-domain", type=str, default=".facebook.com",
                        help="Cookie domain (default: .facebook.com)")
    parser.add_argument("--browser", type=str, default="auto",
                        help="Browser: auto|chromium|google-chrome|brave|edge (default: auto)")
    args = parser.parse_args()

    if not args.url:
        parser.error("URL is required. Usage: python3 scripts/05_auto_scrape_cdp.py <URL> [--target N]")

    if not (args.cookie_file or args.cookie_string):
        print("=" * 60)
        print("FB AUTO-SCRAPE VIA CDP (deep mode v2)")
        print("=" * 60)
    else:
        print("=" * 60)
        print("FB AUTO-SCRAPE VIA CDP (deep mode v2, cookie auth)")
        print("=" * 60)
    print(f"Post URL   : {args.url}")
    print(f"Target     : {args.target or 'no warning threshold'}")
    print(f"Max rounds : {args.max_rounds}")
    print(f"Click pause: {args.click_pause}s")
    print(f"Sort all   : {not args.no_sort_all}")
    print(f"Browser    : {args.browser}")
    if args.cookie_file:
        print(f"Cookie file: {args.cookie_file}")
    if args.cookie_string:
        print(f"Cookie str : {args.cookie_string[:50]}...")
    print(f"CDP target : {CDP_HTTP}")
    print("=" * 60)

    try:
        result = await navigate_and_scrape(
            args.url,
            args.max_scrolls,
            args.target,
            args.max_rounds,
            args.click_pause,
            sort_all=not args.no_sort_all,
            include_images=not args.no_images,
            cookie_file=args.cookie_file,
            cookie_string=args.cookie_string,
            cookie_domain=args.cookie_domain,
        )
        if result:
            print(f"\n✓ Done. Raw file: {result}")
            print(f"\nNext step: python3 scripts/04_clean_data.py {result}")
    except Exception as e:
        print(f"\n❌ Error: {e}")
        # Find the manifest for this URL and mark failed
        try:
            from _data_paths import post_dir
            mf = RunManifest(post_dir(args.url), script="05_auto_scrape_cdp.py")
            if mf.is_resume or mf.started_at:
                mf.error(f"{type(e).__name__}: {e}")
                import traceback as _tb
                mf.error("traceback", traceback=_tb.format_exc())
                mf.finish(status="failed")
        except Exception:
            pass
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())