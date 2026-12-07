param(
    [Parameter(Mandatory, Position=0)]
    [ValidateSet("setup", "pipeline", "day1", "dashboard", "test")]
    [string]$Action
)
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    $python = ".\.venv\Scripts\python.exe"
    if ($Action -eq "setup" -and !(Test-Path $python)) {
        $local = "$HOME\AppData\Local\Programs\Python\Python311\python.exe"
        if (Test-Path $local) { & $local -m venv .venv }
        elseif (Get-Command python3.11 -ErrorAction SilentlyContinue) { python3.11 -m venv .venv }
        elseif ((python -V) -like "Python 3.11.*") { python -m venv .venv }
        else { py -3.11 -m venv .venv }
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
    }
    if (!(Test-Path $python)) { throw "Run .\run.ps1 setup first." }
    switch ($Action) {
        setup     { & $python -m pip install -r requirements.txt }
        pipeline  { & $python pipeline.py }
        day1      { & $python pipeline.py --day1 }
        dashboard { & $python -m streamlit run app/Home.py }
        test      { & $python -m pytest }
    }
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
