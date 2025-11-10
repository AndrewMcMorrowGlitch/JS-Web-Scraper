# Agentic Snapshot

Extract a compact symbolic representation of a modern JS page’s affordances for AI agents using Playwright (Chromium).

## Features

- Opens target URL with full JS execution and waits for `networkidle`.
- Extracts:
  - Buttons, links, and interactive elements with text and CSS selector.
  - Forms with method, action, and input fields (name/type/placeholder/required/selector).
  - Network requests (XHR/fetch) captured during page load and basic interactions.
- Optional React hints: detects common root containers and devtools hook presence.
- Parses JSON-LD (`application/ld+json`) to surface potential entities.
- Outputs YAML or JSON.

## Setup

```bash
./venv/bin/pip install playwright pyyaml
./venv/bin/python -m playwright install chromium
```

## Usage

```bash
./venv/bin/python agentic_snapshot.py --url https://example.com/checkout --format yaml
```

Options:

- `--format` yaml|json (default: yaml)
- `--output` Write to file instead of stdout
- `--max-clicks` Attempt N safe interactions to surface network (default: 3)
- `--timeout-ms` Navigation/action timeout (default: 30000)
- `--headed` Run Chromium with UI (default headless)

## Output Structure (YAML)

```yaml
url: "https://example.com/checkout"
entities:
  - name: Product
    fields: [name, price, quantity]
actions:
  - name: AddToCart
    type: Button
    selector: "#add-cart"
    endpoint: /api/cart
    method: POST
  - name: Checkout
    type: Form
    inputs: [address, payment]
    endpoint: /api/checkout
    method: POST
affordances:
  buttons: [...]
  links: [...]
  interactive: [...]
  forms: [...]
react:
  rootSelectors: [...]
  devtoolsHook: true|false
  renderersCount: n
network:
  - url: https://site/api/cart
    method: POST
    resourceType: fetch
    headers: {...}
    postData: "{\"id\":123,\"qty\":2}"
```

## Notes

- Interactions are conservative: clicks buttons and some same-origin links, navigating back if the site redirects away.
- React top-level component names are not guaranteed without devtools hook; we log presence and root containers.
- For richer network capture, raise `--max-clicks` or drive specific interactions with custom logic.