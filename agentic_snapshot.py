import argparse
import json
import sys
import time
from urllib.parse import urlsplit
from typing import Any, Dict, List, Optional

import yaml
from playwright.sync_api import Playwright, sync_playwright, Browser, Page


def build_argparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Agentic Snapshot: Extract page affordances and network activity"
    )
    parser.add_argument("--url", required=True, help="Target page URL")
    parser.add_argument(
        "--format",
        choices=["yaml", "json"],
        default="yaml",
        help="Output format",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional output file path; defaults to stdout",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Write a cleaned, minimal YAML/JSON snapshot (trimmed network and affordances)",
    )
    parser.add_argument(
        "--max-clicks",
        type=int,
        default=3,
        help="Number of safe interactions to attempt to trigger network requests",
    )
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=30000,
        help="Navigation and action timeout in milliseconds",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run browser headless (default).",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run browser in headed mode (overrides --headless)",
    )
    return parser


def log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def safe_text(el) -> str:
    text = (el.get("text", "") or "").strip()
    if not text:
        for key in ("ariaLabel", "alt", "title"):
            v = el.get(key)
            if v:
                return v.strip()
    return text


def collect_affordances(page: Page) -> Dict[str, Any]:
    js = """
    (() => {
      function cssSelector(el) {
        if (!el) return '';
        if (el.id) return `#${el.id}`;
        const parts = [];
        while (el && el.nodeType === 1 && parts.length < 5) {
          let part = el.tagName.toLowerCase();
          if (el.className && typeof el.className === 'string') {
            const classes = el.className.trim().split(/\s+/).slice(0,2);
            if (classes.length) part += '.' + classes.map(c => c.replace(/[^a-zA-Z0-9_-]/g,'')).join('.');
          }
          const sibling = (n) => {
            let i = 1;
            let s = n;
            while (s = s.previousElementSibling) i++;
            return i;
          };
          part += `:nth-child(${sibling(el)})`;
          parts.unshift(part);
          el = el.parentElement;
        }
        return parts.join(' > ');
      }

      function roleFor(el) {
        const attrRole = el.getAttribute('role');
        if (attrRole) return attrRole;
        const tag = el.tagName.toLowerCase();
        if (tag === 'button') return 'button';
        if (tag === 'a' && el.getAttribute('href')) return 'link';
        if (tag === 'input') {
          const t = el.getAttribute('type') || 'text';
          if (t === 'submit' || t === 'button') return 'button';
          return 'input';
        }
        if (el.hasAttribute('contenteditable')) return 'textbox';
        if (el.hasAttribute('onclick')) return 'button';
        if (el.hasAttribute('tabindex')) return 'interactive';
        return tag;
      }

      function textFor(el) {
        const label = el.getAttribute('aria-label');
        if (label) return label;
        const title = el.getAttribute('title');
        if (title) return title;
        const alt = el.getAttribute('alt');
        if (alt) return alt;
        const txt = (el.innerText || el.textContent || '').trim();
        return txt;
      }

      const buttons = Array.from(document.querySelectorAll('button, [role="button"], input[type="button"], input[type="submit"]')).map(el => ({
        type: 'Button',
        role: roleFor(el),
        text: textFor(el),
        selector: cssSelector(el)
      }));

      const links = Array.from(document.querySelectorAll('a[href]')).map(el => ({
        type: 'Link',
        role: roleFor(el),
        text: textFor(el),
        href: el.getAttribute('href'),
        selector: cssSelector(el),
        target: el.getAttribute('target') || null
      }));

      const interactive = Array.from(document.querySelectorAll('[tabindex], [onclick], [contenteditable="true"]')).map(el => ({
        type: 'Interactive',
        role: roleFor(el),
        text: textFor(el),
        selector: cssSelector(el)
      }));

      const forms = Array.from(document.querySelectorAll('form')).map(form => {
        const inputs = Array.from(form.querySelectorAll('input, textarea, select')).map(inp => ({
          name: inp.getAttribute('name') || null,
          type: (inp.getAttribute('type') || inp.tagName.toLowerCase()),
          placeholder: inp.getAttribute('placeholder') || null,
          required: inp.hasAttribute('required') || false,
          selector: cssSelector(inp)
        }));
        return {
          name: form.getAttribute('name') || form.getAttribute('id') || null,
          method: (form.getAttribute('method') || 'GET').toUpperCase(),
          action: form.getAttribute('action') || null,
          selector: cssSelector(form),
          inputs
        };
      });

      const jsonLdPayloads = Array.from(document.querySelectorAll('script[type="application/ld+json"]')).map(s => {
        try { return JSON.parse(s.textContent); } catch (e) { return null; }
      }).filter(Boolean);

      const reactRootSelectors = [];
      const candidates = ['[data-reactroot]', '#root', '#react-root', '#app', '#__next'];
      for (const sel of candidates) {
        const el = document.querySelector(sel);
        if (el) reactRootSelectors.push(sel);
      }

      const hasDevtoolsHook = !!window.__REACT_DEVTOOLS_GLOBAL_HOOK__;
      let renderersCount = 0;
      try {
        const hook = window.__REACT_DEVTOOLS_GLOBAL_HOOK__;
        if (hook && hook.renderers && typeof hook.renderers.size === 'number') {
          renderersCount = hook.renderers.size;
        }
      } catch (e) {}

      return {
        buttons, links, interactive, forms, jsonLdPayloads, react: {
          rootSelectors: reactRootSelectors,
          devtoolsHook: hasDevtoolsHook,
          renderersCount
        }
      };
    })()
    """
    return page.evaluate(js)


def attempt_interactions(page: Page, max_clicks: int, timeout_ms: int) -> int:
    clicks = 0
    # Try clicking visible buttons first, then links with same-origin hrefs.
    # Use locator to ensure element is attached and visible.
    try:
        log(f"Attempting up to {max_clicks} button clicks")
        for sel in ["button", "[role='button']", "input[type='submit']"]:
            if clicks >= max_clicks:
                break
            locator = page.locator(sel)
            count = locator.count()
            for i in range(min(count, max_clicks - clicks)):
                try:
                    el = locator.nth(i)
                    if el.is_visible():
                        log(f"Clicking {sel} index {i}")
                        el.click(timeout=timeout_ms)
                        page.wait_for_load_state("networkidle", timeout=timeout_ms)
                        log("Post-click network idle")
                        clicks += 1
                except Exception:
                    log(f"Failed to click {sel} index {i}")
                    pass
                if clicks >= max_clicks:
                    break
    except Exception:
        log("Error while clicking buttons")
        pass

    if clicks < max_clicks:
        try:
            log(f"Attempting up to {max_clicks - clicks} link clicks")
            locator = page.locator("a[href]")
            count = locator.count()
            origin = page.url.split("/")[2] if "//" in page.url else None
            for i in range(count):
                if clicks >= max_clicks:
                    break
                try:
                    el = locator.nth(i)
                    if not el.is_visible():
                        continue
                    href = el.get_attribute("href") or ""
                    target = el.get_attribute("target")
                    # Prefer same-origin and non-new-tab
                    if href.startswith("#"):
                        continue
                    if target and target.lower() == "_blank":
                        continue
                    # Click and wait, then navigate back if we left origin
                    prev_url = page.url
                    log(f"Clicking link href={href}")
                    el.click(timeout=timeout_ms)
                    page.wait_for_load_state("networkidle", timeout=timeout_ms)
                    new_url = page.url
                    # If navigation went far away, go back once
                    if origin and ("//" in new_url) and (new_url.split("/")[2] != origin):
                        try:
                            log("Navigated off-origin; going back")
                            page.go_back(timeout=timeout_ms)
                            page.wait_for_load_state("networkidle", timeout=timeout_ms)
                        except Exception:
                            log("Failed to go back after off-origin nav")
                            pass
                    clicks += 1
                except Exception:
                    log("Failed to click link")
                    continue
        except Exception:
            log("Error while clicking links")
            pass

    return clicks


def assemble_output(url: str, affordances: Dict[str, Any], network_events: List[Dict[str, Any]]) -> Dict[str, Any]:
    # Derive actions from forms and button/link affordances
    actions: List[Dict[str, Any]] = []

    # Forms as actions
    for form in affordances.get("forms", []):
        inputs = [inp.get("name") or inp.get("selector") for inp in form.get("inputs", [])]
        actions.append({
            "name": form.get("name") or "Form",
            "type": "Form",
            "selector": form.get("selector"),
            "inputs": [i for i in inputs if i],
            "endpoint": form.get("action"),
            "method": form.get("method"),
        })

    # Buttons/links as actions when they hint at endpoints
    def maybe_endpoint_from_href(href: Optional[str]) -> Optional[str]:
        if not href:
            return None
        # Heuristic: internal API-like paths
        if "/api/" in href or href.endswith(".json"):
            return href
        return None

    for btn in affordances.get("buttons", []):
        name = safe_text(btn)
        actions.append({
            "name": name or "Button",
            "type": btn.get("type"),
            "selector": btn.get("selector"),
            "endpoint": None,
            "method": None,
        })

    for link in affordances.get("links", []):
        name = safe_text(link)
        endpoint = maybe_endpoint_from_href(link.get("href"))
        actions.append({
            "name": name or "Link",
            "type": link.get("type"),
            "selector": link.get("selector"),
            "endpoint": endpoint,
            "method": "GET" if endpoint else None,
        })

    # Entities from JSON-LD
    entities: List[Dict[str, Any]] = []
    for payload in affordances.get("jsonLdPayloads", []):
        try:
            if isinstance(payload, dict):
                t = payload.get("@type") or payload.get("type") or "Entity"
                fields = list(payload.keys())
                entities.append({
                    "name": t,
                    "fields": [f for f in fields if not f.startswith("@")]
                })
            elif isinstance(payload, list):
                for item in payload:
                    if isinstance(item, dict):
                        t = item.get("@type") or item.get("type") or "Entity"
                        fields = list(item.keys())
                        entities.append({
                            "name": t,
                            "fields": [f for f in fields if not f.startswith("@")]
                        })
        except Exception:
            continue

    output: Dict[str, Any] = {
        "url": url,
        "entities": entities,
        "actions": actions,
        "affordances": {
            "buttons": affordances.get("buttons", []),
            "links": affordances.get("links", []),
            "interactive": affordances.get("interactive", []),
            "forms": affordances.get("forms", []),
        },
        "react": affordances.get("react", {}),
        "network": network_events,
    }
    return output


def compact_result(full: Dict[str, Any]) -> Dict[str, Any]:
    # Minimal view: keep url, entities, actions (trimmed), react summary, affordance counts, and simplified network
    actions_min: List[Dict[str, Any]] = []
    for a in full.get("actions", []):
        actions_min.append({
            "name": a.get("name"),
            "type": a.get("type"),
            "selector": a.get("selector"),
            "inputs": a.get("inputs", []),
            "endpoint": a.get("endpoint"),
            "method": a.get("method"),
        })

    aff = full.get("affordances", {})
    affordances_summary = {
        "buttons": len(aff.get("buttons", [])),
        "links": len(aff.get("links", [])),
        "interactive": len(aff.get("interactive", [])),
        "forms": len(aff.get("forms", [])),
    }

    # Unique network endpoints (method + url), drop headers/postData
    seen = set()
    network_min: List[Dict[str, Any]] = []
    for ev in full.get("network", []):
        key = (ev.get("method"), ev.get("url"))
        if key in seen:
            continue
        seen.add(key)
        network_min.append({
            "method": ev.get("method"),
            "url": ev.get("url"),
            "type": ev.get("resourceType"),
        })

    return {
        "url": full.get("url"),
        "entities": full.get("entities", []),
        "actions": actions_min,
        "react": full.get("react", {}),
        "affordances_summary": affordances_summary,
        "network": network_min,
    }


def main():
    parser = build_argparser()
    args = parser.parse_args()

    headless = True
    if args.headed:
        headless = False

    network_events: List[Dict[str, Any]] = []

    def on_request(req):
        try:
            resource_type = req.resource_type
        except Exception:
            resource_type = None
        if resource_type not in ("xhr", "fetch"):
            return
        try:
            log(f"NETWORK {req.method} {req.url}")
        except Exception:
            pass
        ev = {
            "url": req.url,
            "method": req.method,
            "resourceType": resource_type,
            "headers": None,
            "postData": None,
        }
        try:
            ev["headers"] = req.headers
        except Exception:
            pass
        try:
            ev["postData"] = req.post_data()  # may be None
        except Exception:
            pass
        network_events.append(ev)

    with sync_playwright() as p:
        log(f"Launching Chromium ({'headed' if not headless else 'headless'})")
        browser: Browser = p.chromium.launch(headless=headless)
        context = browser.new_context()
        page: Page = context.new_page()
        page.set_default_timeout(args.timeout_ms)
        page.on("request", on_request)

        log(f"Navigating to {args.url} (waiting for networkidle)")
        page.goto(args.url, wait_until="networkidle")
        log(f"Navigation complete: {page.url}")

        # Collect affordances before interactions
        log("Collecting affordances (pre interactions)")
        affordances = collect_affordances(page)
        log(
            "Pre: buttons=%d links=%d interactive=%d forms=%d" % (
                len(affordances.get("buttons", [])),
                len(affordances.get("links", [])),
                len(affordances.get("interactive", [])),
                len(affordances.get("forms", [])),
            )
        )

        # Attempt a few safe interactions to surface network requests
        log("Attempting interactions to surface network requests")
        clicks = attempt_interactions(page, max_clicks=args.max_clicks, timeout_ms=args.timeout_ms)
        log(f"Interactions complete; clicks performed: {clicks}")

        # Collect again after interactions (in case DOM changed)
        log("Collecting affordances (post interactions)")
        affordances_post = collect_affordances(page)
        log(
            "Post: buttons=%d links=%d interactive=%d forms=%d" % (
                len(affordances_post.get("buttons", [])),
                len(affordances_post.get("links", [])),
                len(affordances_post.get("interactive", [])),
                len(affordances_post.get("forms", [])),
            )
        )
        # Merge forms/buttons/links ensuring uniqueness by selector
        def by_selector(items):
            seen = set()
            merged = []
            for it in items:
                sel = it.get("selector")
                key = (it.get("type"), sel)
                if key in seen:
                    continue
                seen.add(key)
                merged.append(it)
            return merged

        affordances["buttons"] = by_selector(affordances.get("buttons", []) + affordances_post.get("buttons", []))
        affordances["links"] = by_selector(affordances.get("links", []) + affordances_post.get("links", []))
        affordances["interactive"] = by_selector(affordances.get("interactive", []) + affordances_post.get("interactive", []))
        affordances["forms"] = by_selector(affordances.get("forms", []) + affordances_post.get("forms", []))

        log("Assembling output")
        result_full = assemble_output(args.url, affordances, network_events)
        result = compact_result(result_full) if args.compact else result_full
        log(
            "Output: actions=%d entities=%d network=%d" % (
                len(result.get("actions", [])),
                len(result.get("entities", [])),
                len(result.get("network", [])),
            )
        )

        if args.format == "json":
            payload = json.dumps(result, indent=2)
        else:
            payload = yaml.safe_dump(result, sort_keys=False, allow_unicode=True)

        # Auto-save file for compact mode when no output path provided
        auto_path: Optional[str] = None
        if args.output:
            out_path = args.output
        elif args.compact:
            host = urlsplit(args.url).netloc or "page"
            ext = "json" if args.format == "json" else "yaml"
            auto_path = f"snapshot_{host}.{ext}"
            out_path = auto_path
        else:
            out_path = None

        if out_path:
            log(f"Writing output to {out_path}")
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(payload)
            # Also echo to stdout when not explicitly requested
            if auto_path:
                log("Writing output to stdout")
                print(payload)
        else:
            log("Writing output to stdout")
            print(payload)

        try:
            log("Closing browser")
            browser.close()
        except Exception:
            log("Failed to close browser cleanly")
            pass


if __name__ == "__main__":
    main()