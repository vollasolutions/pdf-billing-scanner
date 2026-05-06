# PDF Scanner — Setup Guide

## What this does

Watches `~/Documents/inbox/` for new PDFs from your Brother ADS-740D scanner,
classifies them with a local LLM (Qwen2.5-32B via Ollama), and uploads them to
Google Drive under `Documents / {Year} / {Category} / {filename}.pdf`.

- Digital PDFs: text extracted via pdfplumber
- Scanned/image PDFs: falls back to Llama 3.2 Vision OCR
- Low-confidence results go to `~/Documents/holding/` for manual review
- Originals move to `~/Documents/processed/` after a successful upload

---

## Step 1: Bootstrap the environment

```bash
cd ~/code/pdf-scanner
bash scripts/setup.sh
```

This installs Python 3.12, uv, and Ollama via Homebrew, pulls both LLM models
(~28GB total — allow time for downloads), and installs Python dependencies.

---

## Step 2: Set up Google Drive API credentials

### 2a. Create a Google Cloud project

1. Open <https://console.cloud.google.com/>
2. Click the project dropdown at the top → **New Project**
3. Name it `home-doc-scanner` (or anything) → **Create**

### 2b. Enable the Google Drive API

1. With your project selected, go to **APIs & Services → Library**
2. Search for **Google Drive API** → click it → **Enable**

### 2c. Configure the OAuth consent screen

1. Go to **APIs & Services → OAuth consent screen**
2. User type: **External** → **Create**
3. Fill in:
   - App name: `Home Document Scanner`
   - User support email: your Gmail address
   - Developer contact: your Gmail address
4. Click **Save and Continue** through Scopes (no changes needed here)
5. On the **Test users** page → **Add users** → add your own Gmail address
6. Click **Save and Continue** → **Back to Dashboard**

### 2d. Create OAuth credentials

1. Go to **APIs & Services → Credentials**
2. Click **Create Credentials → OAuth 2.0 Client ID**
3. Application type: **Desktop app**
4. Name: `pdf-scanner`
5. Click **Create**
6. Click **Download JSON** on the confirmation screen
7. Save the file as:
   ```
   ~/code/pdf-scanner/credentials.json
   ```

### 2e. Run the one-time OAuth flow

```bash
cd ~/code/pdf-scanner
uv run python scripts/auth_gdrive.py
```

A browser window will open. Log in with the Google account you want to use,
then click **Allow**. The script writes `token.json` and exits.

> **Security note:** `credentials.json` and `token.json` are listed in
> `.gitignore`. Never commit them. Treat `token.json` like a password.

---

## Step 3: Test the pipeline manually

Before loading the background service, run it interactively to verify
everything works:

```bash
cd ~/code/pdf-scanner
uv run pdf-scanner
```

Then, in another terminal:

```bash
# Drop a digital PDF
cp /path/to/some.pdf ~/Documents/inbox/

# Watch the log
tail -f ~/code/pdf-scanner/logs/pipeline.log
```

You should see:
```
INFO  pdf_scanner.watcher: Enqueuing some.pdf for processing
INFO  pdf_scanner.extractor: Extracted 1234 chars via pdfplumber from some.pdf
INFO  pdf_scanner.classifier: Classification: year=2024 category=Banking confidence=0.91 ...
INFO  pdf_scanner.uploader: Uploaded '2024-03-15_WellsFargo_Statement.pdf' -> Drive/...
INFO  pdf_scanner.pipeline: Done: some.pdf -> Drive/2024/Banking/...
```

Stop with `Ctrl-C`.

---

## Step 4: Load as a background service (launchd)

```bash
launchctl load ~/Library/LaunchAgents/com.willh.pdf-scanner.plist
```

The pipeline now starts automatically at login and restarts if it crashes.

### Useful launchd commands

```bash
# Check if running (exit code 0 = running cleanly)
launchctl list | grep pdf-scanner

# View launchd-level output (startup errors, crash messages)
tail -f ~/code/pdf-scanner/logs/launchd.stderr.log

# View application log (document processing events)
tail -f ~/code/pdf-scanner/logs/pipeline.log

# Stop the service
launchctl unload ~/Library/LaunchAgents/com.willh.pdf-scanner.plist

# Restart after config changes
launchctl unload ~/Library/LaunchAgents/com.willh.pdf-scanner.plist
launchctl load  ~/Library/LaunchAgents/com.willh.pdf-scanner.plist
```

---

## Customising categories

Edit `config.toml`:

```toml
[categories]
list = [
  "Mortgage",
  "Banking",
  "Utilities",
  "Insurance",
  "Medical",
  "Taxes",
  "Auto",
  "Investment",
  "Other",
  # Add your own:
  "HOA",
  "Education",
]
```

No code changes needed. Restart the service after editing:

```bash
launchctl unload ~/Library/LaunchAgents/com.willh.pdf-scanner.plist
launchctl load  ~/Library/LaunchAgents/com.willh.pdf-scanner.plist
```

---

## Tuning the confidence threshold

In `config.toml`:

```toml
[classification]
confidence_threshold = 0.75   # default
```

- **Lower (e.g. 0.65):** auto-files more documents; may mis-file occasionally
- **Higher (e.g. 0.85):** routes more documents to holding for review; more conservative

---

## Handling the holding/ folder

Documents in `~/Documents/holding/` are renamed with diagnostic prefixes:

```
HOLD_20240315_143022_low_confidence_0.62_2024_Medical_doc.pdf
HOLD_20240315_144501_extraction_failed_receipt.pdf
HOLD_20240315_150033_classification_failed_invoice.pdf
```

To manually process a held document:
1. Review the file
2. Rename it if desired
3. Move it to `~/Documents/inbox/` — the pipeline will re-process it

---

## Memory and model notes (32GB Apple Silicon)

| Model | Size (Q4_K_M) | Use |
|---|---|---|
| qwen2.5:32b | ~20 GB | Text classification |
| llama3.2-vision:11b | ~8 GB | Vision OCR fallback |

Both models together use ~28 GB, leaving ~4 GB headroom for macOS.
Ollama loads models lazily and keeps them resident; vision is only loaded
when pdfplumber fails, so both are rarely loaded simultaneously.

To reduce memory usage when idle, add `OLLAMA_KEEP_ALIVE=5m` to the Ollama
launchd plist (unloads models after 5 minutes of inactivity).

---

## Enabling debug logging

Uncomment the `PDF_SCANNER_DEBUG` line in the launchd plist:

```xml
<key>PDF_SCANNER_DEBUG</key>
<string>1</string>
```

Then restart the service. This logs every Ollama request/response,
file system event, and folder ID lookup.

---

## Project structure

```
~/code/pdf-scanner/
├── config.toml              ← edit categories and thresholds here
├── credentials.json         ← GCP OAuth secret (you download this)
├── token.json               ← GDrive auth token (generated by auth script)
├── pyproject.toml           ← Python project manifest
├── src/pdf_scanner/
│   ├── main.py              ← entry point
│   ├── watcher.py           ← FSEvents inbox watcher
│   ├── extractor.py         ← pdfplumber + vision OCR
│   ├── classifier.py        ← Qwen2.5-32B classification
│   ├── uploader.py          ← Google Drive upload
│   └── pipeline.py          ← orchestrator
├── scripts/
│   ├── setup.sh             ← one-shot bootstrap
│   └── auth_gdrive.py       ← one-time OAuth flow
└── logs/
    ├── pipeline.log         ← rotating application log
    ├── launchd.stdout.log   ← launchd stdout
    └── launchd.stderr.log   ← launchd stderr

~/Library/LaunchAgents/
└── com.willh.pdf-scanner.plist  ← background service definition

~/Documents/
├── inbox/      ← drop PDFs here
├── processed/  ← original files after successful upload
└── holding/    ← manual review queue
```
