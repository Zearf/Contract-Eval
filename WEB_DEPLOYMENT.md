# Contract Quantities for the web

Choose **Measure 1** or **Measure 2**, upload the proposals and the Excel estimate, then extract the handwritten quantities and notes. Review the matches before downloading Excel. The web version reads every proposal page automatically. Visitors can use the link without creating an account.

## Put it online

1. Extract the ZIP and put the extracted project in a repository or upload it to a web host that builds Dockerfiles.
2. Create a web service from the included Dockerfile. Use one running instance and configure its health check to use `/health`. The app listens on the host's `PORT` or port `8000` by default.
3. Set the following variables in the hosting provider's settings.

   | Setting | Value |
   |---|---|
   | `GEMINI_API_KEY` | A [Google AI Studio API key](https://aistudio.google.com/api-keys). Set it as a secret on the host. |
   | `APP_ORIGIN` | The public HTTPS address, without a path. Render's `RENDER_EXTERNAL_URL` is used if this setting is omitted there. |
   | `GEMINI_MODEL` | Optional Gemini model that supports images and structured output. Defaults to `gemini-3.5-flash-lite`. |
   | `MAX_DOCUMENT_PAGES` | Optional combined proposal page limit. Defaults to 30. |
   | `MAX_PAGES_PER_HOUR` | Optional site-wide rolling page limit per running instance. Defaults to 120. |

4. Open the public HTTPS URL. Try a marked proposal and an estimate with **Title** and **Quantity** columns. Check the exported quantities and notes for the selected measure.

For a free-only deployment, create the key in a project on the [Gemini API Free tier](https://ai.google.dev/gemini-api/docs/billing) and leave paid billing disabled. The app reports a usage limit when Gemini returns a quota error. If upgrading an existing deployment, add `GEMINI_API_KEY` and remove the old `OPENAI_API_KEY` and `OPENAI_MODEL` settings. The Windows application's ChatGPT sign-in uses its existing local integration.

Anyone who can open the public link can consume its extraction allowance. The site accepts up to 12 proposals with a combined size of 15 MB and one estimate of up to 15 MB. It runs up to three extractions at once. Limits and visitor documents are stored in memory for a single instance. Restarting the service clears progress and resets its rate window. Idle sessions expire after 30 minutes and are cleaned up on subsequent visits. Keep the service to one instance so browser sessions and usage limits are consistent.

The service keeps uploads in memory and sends proposal page images to Google Gemini during extraction. Estimate title matching runs on the app server. [Google's unpaid-service terms](https://ai.google.dev/gemini-api/terms) prohibit submitting sensitive, confidential, or personal information to that tier. Use redacted or sample documents with it. **Start another batch** clears the current uploads and results. The Excel file is generated on demand and downloaded directly by the visitor.

## Review and export

1. On the first screen, choose the measurement round. Add proposal PDF, PNG or JPG files and a separate Excel estimate in `.xls` or `.xlsx` format.
2. Choose **Continue to extraction**, then **Extract quantities and notes**.
3. Review the extracted proposal rows alongside their source pages. Unique exact titles are preselected. For similar or missing titles, choose an estimate item or **Add as new estimate item**. To rename an existing item in the export, expand **Edit estimate title**. Resolve handwriting flags and duplicate assignments before downloading.
4. Choose **Download Excel**. The workbook keeps the estimate rows in order with the 17 columns from the output sample. For the next measurement, upload the previous export as the estimate to carry the earlier quantities and notes forward.

| Handwritten annotation | Selected measure quantity | Selected measure note |
|---|---:|---|
| 4 | 4 | |
| Verify on site | | Verify on site |
| 4 – verify on site | 4 | verify on site |

The estimate's **Quantity** becomes **Contract Quantity**. Measure 1 writes to **Measure 1 Quantity** and **Note 1**. Measure 2 writes to **Measure 2 Quantity** and **Note 2**. **Final Quantity** stays blank unless it was already supplied in the estimate.

## Run locally

With Python 3.12, install the dependencies with `python -m pip install -r requirements-web.txt`, run `python hosted.py`, and open <http://localhost:8000>. Set `GEMINI_API_KEY` in your environment to enable extraction. Run `python -m unittest -v test_app test_hosted` to verify the local processing and web routes.
