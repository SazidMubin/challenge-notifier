# challenge.gov.bd Competition Notifier

A lightweight Python script that checks **Bangladesh's National Innovation Repository** (`https://challenge.gov.bd/`) for newly published competitions and sends you an email alert via Gmail (or any SMTP server).

## 1. Install dependencies

```bash
pip install -r requirements.txt
```

## 2. Set up a Gmail App Password

Gmail blocks normal account passwords in SMTP scripts. Create a dedicated 16-character App Password:

1. Turn on **2-Step Verification** in your Google Account security settings.
2. Go to **Google Account → Security → App passwords**.
3. Create an app password (for example, name it `Challenge Notifier`) and copy the 16-character code.

## 3. Configure environment variables

On Linux / macOS:

```bash
export SMTP_USER="your_email@gmail.com"
export SMTP_PASSWORD="your_16_char_app_password"
export NOTIFY_EMAIL="your_email@gmail.com"
```

On Windows PowerShell:

```powershell
$env:SMTP_USER="your_email@gmail.com"
$env:SMTP_PASSWORD="your_16_char_app_password"
$env:NOTIFY_EMAIL="your_email@gmail.com"
```

*(Optional)* Set `NOTIFY_ON_FIRST_RUN=true` if you want an email listing the currently active challenges on your very first run.

## 4. Test locally

```bash
# 1. Verify Gmail SMTP settings
python challenge_notifier.py --test-email

# 2. Preview what the scraper finds (no email sent, no state saved)
python challenge_notifier.py --dry-run

# 3. Run for real (saves baseline to seen_challenges.json)
python challenge_notifier.py
```

## 5. Run automatically

### Option A: Local cron job (Linux / macOS)

Run `crontab -e` and add a line to check every 6 hours:

```cron
0 */6 * * * cd /path/to/folder && SMTP_USER="you@gmail.com" SMTP_PASSWORD="app_password" NOTIFY_EMAIL="you@gmail.com" /usr/bin/python3 challenge_notifier.py >> notifier.log 2>&1
```

### Option B: Free cloud automation with GitHub Actions

Save this as `.github/workflows/check-challenges.yml` in a private GitHub repository containing `challenge_notifier.py` and `requirements.txt`, and add `SMTP_USER`, `SMTP_PASSWORD`, and `NOTIFY_EMAIL` under **Settings → Secrets and variables → Actions**:

```yaml
name: Check challenge.gov.bd

on:
  schedule:
    - cron: "0 */6 * * *"
  workflow_dispatch:

permissions:
  contents: write

jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install -r requirements.txt
      - run: python challenge_notifier.py
        env:
          SMTP_USER: ${{ secrets.SMTP_USER }}
          SMTP_PASSWORD: ${{ secrets.SMTP_PASSWORD }}
          NOTIFY_EMAIL: ${{ secrets.NOTIFY_EMAIL }}
      - name: Save state file
        run: |
          if [ -f seen_challenges.json ]; then
            git config user.name "github-actions[bot]"
            git config user.email "github-actions[bot]@users.noreply.github.com"
            git add seen_challenges.json
            git diff --cached --quiet || git commit -m "Update seen challenges"
            git push
          fi
```

## Troubleshooting

If `challenge.gov.bd` switches to rendering its challenge cards purely via client-side JavaScript in the future, `--dry-run` will log a notice that 0 challenge links matched static HTML. In that case, swap `fetch_html()` to use Playwright (`sync_playwright`) or target the JSON API endpoint shown in your browser's Network tab.
