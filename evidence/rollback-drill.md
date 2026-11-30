# Release and Rollback Drill

Sanitized evidence from the private production environment:

- A real Coding Mission created a bounded change candidate.
- Automated tests passed before review.
- An independent Reviewer Agent reviewed the Diff.
- A ReleaseBundle bound file hashes, tests, review and service target.
- A controlled release completed with file hash and consecutive health checks.
- A separate fault drill intentionally failed post-deployment health validation.
- The executor restored the previous files and restarted the registered service.
- Final Mission state: rolled_back.

No production credentials, customer data, portfolio data or private market
records are included in this repository.
