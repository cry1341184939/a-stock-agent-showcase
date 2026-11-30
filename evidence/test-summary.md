# Test Summary

## Public Showcase

Verified on Python 3.10:

```text
Ran 215 tests
OK
```

Reproduce with:

```powershell
.\run_tests.ps1
```

The same demo and test suite were also run from a fresh export of the staged
Git tree, so the result does not depend on untracked local files.

## Private Production Suite

The production workspace recorded:

```text
1930 tests
11 skipped
OK
```

That full suite depends on private data adapters and is not included in this
repository. The public repository must not claim that all 1,930 tests are
independently reproducible from the sanitized source.
