$ErrorActionPreference = "Stop"

$env:PYTHONPATH = "$PSScriptRoot;$PSScriptRoot\agent-workspace"
python -X utf8 "$PSScriptRoot\examples\run_demo.py"
python -X utf8 -m unittest discover `
  -s "$PSScriptRoot\tests" `
  -p "test_*.py" `
  -v
