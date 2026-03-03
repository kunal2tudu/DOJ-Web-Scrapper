# DOJ Epstein Disclosures Scraper

A robust Python web scraper designed to download all files (PDFs, audio, video) from the 12 data sets published on the [DOJ Epstein Disclosures](https://www.justice.gov/epstein/doj-disclosures) website.

## Features

- **Automated Authentication**: Uses a headful Playwright browser to seamlessly pass the Akamai bot check ("I am not a robot") and the DOJ age gate, obtaining the necessary session cookies.
- **Comprehensive Scraping**: Automatically identifies the total number of pages per dataset and discovers all verifiable file links (supports documents, audio, and video formats).
- **Resilient Downloading**: Implements exponential back-off on rate limits (HTTP 429) and network errors, ensuring reliable downloads.
- **Smart Resume**: Checks if files are already downloaded and valid (e.g., skips non-empty files and verifies PDF `%PDF` header bytes), avoiding redundant work.
- **Interactive Prompts**: Estimates file sizes and download times, prompting the user for confirmation before starting a dataset's download.

## Requirements

Ensure you have Python 3 installed. This script requires `playwright` and `beautifulsoup4`. 

```bash
pip install playwright beautifulsoup4 lxml
playwright install chromium
```

## Usage

Run the scraper directly. By default, it will process all 12 datasets and save downloads to a `./downloads` directory.

```bash
python scraper.py
```

### Options

- `--datasets`: Specify which datasets to scrape (1-indexed). 
  ```bash
  python scraper.py --datasets 1 3 5
  ```
- `--output-dir`: Set a custom output directory for the downloaded files.
  ```bash
  python scraper.py --output-dir /path/to/custom/dir
  ```
- `--dry-run`: Scrape the URLs and save them to text files without downloading the actual files.
  ```bash
  python scraper.py --dry-run
  ```

## How It Works

1. **Authentication:** The script launches a Chromium browser, visits a designated file link to trigger the bot check, and then clicks through the "Yes" button on the age gate.
2. **Session Sharing:** The authenticated cookies are reused through Playwright's API context for all subsequent background requests.
3. **Pagination & Extraction:** For each dataset, the scraper probes the first page to identify the last pagination number, then visits all pages to extract valid media links.
4. **Fetching:** Downloads the files respecting random delays between fetches to mimic polite behavior and evade rate limiting.
