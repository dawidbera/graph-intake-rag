Output docs/assets/demo.gif

Set Shell "bash"
Set FontSize 14
Set Width 1200
Set Height 720
Set Theme "Catppuccin Mocha"
Set Padding 20

Type "curl -s http://localhost:8000/health | python3 -m json.tool"
Enter
Sleep 2s

Type ".venv/bin/python scripts/demo_e2e.py"
Enter
Sleep 6s

Type "curl -s http://localhost:8090/_mock/drafts | python3 -m json.tool"
Enter
Sleep 3s
