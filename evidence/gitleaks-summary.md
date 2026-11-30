# Gitleaks Summary

- Tool: Gitleaks 8.30.1
- Scan target: staged Git tree export
- Scanned bytes: approximately 1.76 MB
- Result: no leaks found
- Performed: 2026-11-30

The worktree scan initially matched a synthetic `api_key` value used by a
redaction regression test. The test fixture now carries a precise
`gitleaks:allow` annotation. Generated `__pycache__` files are never staged.

After the first real commit, run:

```powershell
gitleaks git . --no-banner --redact
```

If any real credential is ever found in Git history, revoke it immediately.
Deleting the file in a later commit is not sufficient.
