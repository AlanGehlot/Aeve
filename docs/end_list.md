# Future Roadmap & B2B Considerations (End List)

## 1. Enterprise LSP Distribution (Air-Gapped B2B)
**Problem:** Enterprise/B2B clients have strict firewalls that block applications from downloading executables (like LSP binaries) at runtime.  
**Solution:** Do not download LSP binaries automatically from the app. Instead, use an offline packaging model.

* **Option A (Offline Plugin Packs):** Provide `.zip` files on the website (e.g., `aeve-python-lsp.zip`). The user downloads them via browser, moves them past the air-gap, and loads them into Aeve via an "Install Offline Plugin" UI. Aeve extracts them to `~/.aeve/plugins/`.
* **Option B (Custom Dynamic Installer):** On the download page, B2B users check boxes for the languages they need. The cloud server dynamically zips the core Aeve app + the selected LSP binaries into a single, custom `aeve-enterprise-setup.exe`.
* **Cost Factor:** Bandwidth for serving these binaries from a website is negligible (~$0.004 per 50MB) compared to B2B subscription pricing, making this highly scalable.

## 2. Autonomous Web Browsing (Playwright)
**Problem:** UI development requires visually inspecting the rendered code, but Playwright/Puppeteer installs massive browser binaries that B2B clients might flag as bloat or security risks if bundled by default.
**Solution:** Build it as an external package (e.g. `aeve_web`).
* It will be strictly opt-in during packaging (like the LSP binaries).
* When installed, it hooks into the Vision system, allowing the agent to spin up localhost, take screenshots, and auto-fix CSS alignment natively.
