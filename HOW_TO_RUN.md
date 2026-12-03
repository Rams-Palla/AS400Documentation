# How to Run the AS400 Documentation Tool
### A step-by-step guide for everyone — no technical background needed

---

## What Does This Tool Do?

This tool takes an IBM AS400 source code file (a ZIP file) and automatically generates
professional technical documentation from it. The output includes:

- A searchable **HTML website** you can open in any browser
- A structured **JSON file** with all documentation data
- A **ZIP package** with diagrams and reference pages

Think of it like feeding raw source code into a machine and getting a clean,
readable documentation website out the other end.

---

## What You Need Before Starting

Before running the tool, make sure you have the following installed on your computer:

### 1. Python 3.12
- Download from: https://www.python.org/downloads/
- During installation, check the box that says **"Add Python to PATH"**
- To verify it is installed, open a terminal and type:
  ```
  python --version
  ```
  You should see something like `Python 3.12.x`

### 2. Git
- Download from: https://git-scm.com/downloads
- This is used to download the project code

### 3. VS Code (Recommended Editor)
- Download from: https://code.visualstudio.com/
- This is where you will run all the commands

### 4. The Project Files
- You need access to this GitHub repository
- You also need the source ZIP file: `AS400_CLMAPP_Synthetic_Source.zip`
  (this file is already inside the project folder)

---

## STEP 1 — Download the Project

Open a terminal (Command Prompt or PowerShell) and run:

```powershell
# This downloads the project to your computer
git clone <your-github-repo-url>

# Go into the project folder
cd AS400Documentation
```

> **Note:** Replace `<your-github-repo-url>` with the actual GitHub link of this project.
> Example: `https://github.com/yourname/AS400Documentation`

---

## STEP 2 — Switch to the Correct Branch

The project has multiple versions (called "branches"). Use the merged branch
which has all the latest working code:

```powershell
# Switch to the branch that has all the combined code
git checkout sai/merged
```

> **What is a branch?** Think of it like different versions of the same document.
> `sai/merged` is the most complete and up-to-date version.

---

## STEP 3 — Create a Virtual Environment

A virtual environment is like a clean, isolated workspace for Python.
It keeps this project's dependencies separate from other Python projects on your computer.

```powershell
# Create the virtual environment (only needed once)
python -m venv .venv
```

Then activate it:

```powershell
# Activate the virtual environment (needed every time you open a new terminal)
.\.venv\Scripts\Activate.ps1
```

> **You will know it worked** when you see `(.venv)` appear at the start of your terminal line.
> Example: `(.venv) PS C:\Sai\AS-400_documentation\AS400Documentation>`

> **If you get an error** about execution policy, run this first:
> ```powershell
> Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
> ```
> Then try activating again.

---

## STEP 4 — Install Required Packages

These are the Python libraries the tool needs to run. Install them with:

```powershell
# Install only the packages needed for local runs
pip install openai pydantic==2.11.3 python-dotenv==1.2.4 azure-identity==1.27.0 httpx==0.28.1
```

> **What is this doing?** It is downloading and installing the tools this project
> depends on — similar to installing apps on your phone before using them.

---

## STEP 5 — Set Your API Credentials Securely

Instead of storing sensitive API keys in a file (which is a security risk),
you will set them directly in your terminal. These values **only exist for that
terminal session** and are never saved to disk or pushed to GitHub.

```powershell
# Your Azure OpenAI endpoint URL
$env:AZURE_OPENAI_ENDPOINT = 'https://as-400-proj.services.ai.azure.com'

# Your Azure OpenAI API key (keep this private — do not share it)
$env:AZURE_OPENAI_KEY = 'your-actual-api-key-here'
```

> **Why this is safer than putting keys in a file:**
> - Keys set this way are never written to disk
> - They disappear automatically when you close the terminal
> - They cannot accidentally be pushed to GitHub
> - Each team member uses their own key without sharing it

> **Where to find your API key:**
> Go to your Azure Portal → Azure OpenAI resource → Keys and Endpoint section

The `config/.env` file handles the non-sensitive settings (model name, mode, etc.)
and is already configured correctly. You only need to set the two values above.

---

## STEP 6 — Run the Documentation Generator

This is the main command that starts the whole process.
It reads the ZIP file and runs it through the AI pipeline:

```powershell
# Set the environment (tells the tool to run locally)
$env:APP_MODE = 'local'
$env:APP_DATA = '.runtime/headless'
$env:AGENT_RUNTIME = 'openai'

# Start the documentation generation
python -m app.cli run AS400_CLMAPP_Synthetic_Source.zip --name 'CLMAPP'
```

> **What happens now?**
> - The tool will print a `project_id` and `run_id` — **copy the project_id**, you will need it
> - The AI agents (A1, A2, A3, A4) will start processing the source code
> - This may take a few minutes depending on your internet speed
> - You will see progress messages like `[A1] 1/5 — processing...`

**Example output:**
```
Project ID: a1b2c3d4e5f6...
Run ID:     f6e5d4c3b2a1...
```

---

## STEP 7 — Check the Status (Optional)

While the tool is running, open a **second terminal window** and check the progress:

```powershell
# Set environment in the new terminal too
$env:APP_MODE = 'local'
$env:APP_DATA = '.runtime/headless'

# Replace the value below with your actual project ID from Step 6
$project = 'paste-your-project-id-here'

# Check current status
python -m app.cli status $project
```

**Possible status values and what they mean:**

| Status | Meaning |
|---|---|
| `queued` | Waiting to start |
| `running` | Currently processing |
| `awaiting_review` | Done! Waiting for your approval |
| `published` | Final documentation is ready |
| `failed` | Something went wrong — check the error message |

---

## STEP 8 — Approve the Documentation

Once the status shows `awaiting_review`, the AI has finished generating the documentation.
You now need to approve it before it can be published:

```powershell
# Approve the generated documentation (revision 1 = first draft)
python -m app.cli approve $project --revision 1
```

> **What is this?** This is a review gate — a checkpoint where a human confirms
> the documentation looks good before it is officially released.

---

## STEP 9 — Publish the Documentation

After approving, publish it to create the final release package:

```powershell
# Publish the approved documentation
python -m app.cli publish $project
```

> This creates the final ZIP file with the complete documentation bundle
> including HTML pages, JSON data, and diagrams.

---

## STEP 10 — View the Documentation in Your Browser

Start the local web server to view the documentation:

```powershell
# Start the viewer on port 8000
python -m app.cli serve $project --port 8000
```

Then open your browser and go to:

**http://127.0.0.1:8000**

> You will see a professional documentation website with:
> - A navigation sidebar on the left
> - All sections like Programs, Database, Rules, Architecture, etc.
> - A search box to find anything quickly
> - Diagrams showing how programs connect to each other

---

## All Commands in One Place (Quick Reference)

```powershell
# ================================================================
# ONE-TIME SETUP (only do this once when setting up the project)
# ================================================================

git clone <repo-url>
cd AS400Documentation
git checkout sai/merged
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install openai pydantic==2.11.3 python-dotenv==1.2.4 azure-identity==1.27.0 httpx==0.28.1

# ================================================================
# EVERY TIME YOU RUN (paste all of these into your terminal)
# ================================================================

# --- App settings (non-sensitive) ---
$env:APP_MODE = 'local'
$env:APP_DATA = '.runtime/headless'
$env:AGENT_RUNTIME = 'openai'

# --- API credentials (sensitive — set here, never in a file) ---
$env:AZURE_OPENAI_ENDPOINT = 'https://as-400-proj.services.ai.azure.com'
$env:AZURE_OPENAI_KEY = 'your-actual-api-key-here'

# ================================================================
# RUN THE TOOL
# ================================================================

# Start generation — copy the project_id printed in the output
python -m app.cli run AS400_CLMAPP_Synthetic_Source.zip --name 'CLMAPP'

# Set project ID (replace with your actual ID from above)
$project = 'your-project-id-here'

# Check status (run in a second terminal if needed)
python -m app.cli status $project

# Approve and publish once status shows 'awaiting_review'
python -m app.cli approve $project --revision 1
python -m app.cli publish $project

# View in browser at http://127.0.0.1:8000
python -m app.cli serve $project --port 8000
```

---

## Troubleshooting Common Issues

### "Execution Policy" error when activating venv
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
```
Then try `.\.venv\Scripts\Activate.ps1` again.

### "Module not found" error
Make sure your virtual environment is activated — you should see `(.venv)` in your terminal.
If not, run: `.\.venv\Scripts\Activate.ps1`

### "OpenAI API call failed" error
- Check your internet connection
- Make sure you set `$env:AZURE_OPENAI_ENDPOINT` and `$env:AZURE_OPENAI_KEY` in your terminal (Step 5)
- These environment variables disappear when you close the terminal — you must set them again each session
- The Azure OpenAI service may be temporarily unavailable — wait a minute and retry

### "API key not found" or "Endpoint missing" error
```powershell
# Re-run these in your terminal to restore the credentials for this session
$env:AZURE_OPENAI_ENDPOINT = 'https://as-400-proj.services.ai.azure.com'
$env:AZURE_OPENAI_KEY = 'your-actual-api-key-here'
```

### Status stays on "failed"
```powershell
# Retry the failed phase
python -m app.cli status $project
```
Check the error message in the output and refer to the section above that matches.

### Port 8000 already in use
```powershell
# Use a different port number
python -m app.cli serve $project --port 8080
# Then open http://127.0.0.1:8080
```

---

## Project Folder Structure (What Each Folder Does)

```
AS400Documentation/
│
├── app/                  → Main application code (the engine)
├── blueprints/           → AI agent instructions and rules
├── config/               → Configuration files (.env settings)
├── docs/                 → Technical documentation for developers
├── samples/              → Example outputs and test files
├── scripts/              → Helper scripts
├── tests/                → Automated tests
│
├── AS400_CLMAPP_Synthetic_Source.zip  → The sample IBM i source file to process
├── requirements.txt      → Full list of Python packages (for Azure deployment)
└── HOW_TO_RUN.md         → This file!
```

---

## Need Help?

If something is not working:
1. Read the error message carefully — it usually tells you what went wrong
2. Make sure you followed every step in order
3. Make sure `(.venv)` is visible in your terminal before running any command
4. Check that `config/.env` exists and has the correct values
