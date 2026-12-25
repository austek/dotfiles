# Pull Requests

- **PR Skills**: Use `create-pr-oss`, `review-pr-oss` and `land-pr-oss` (plugin `pr-workflow-oss@ustekai-skills`). `land-pr-oss` replies to the threads it fixes and never resolves them; the reviewer does.
- **PR Batching** (personal and OSS repos only): Open a PR at 80 files or more, never above 100 (`git diff --name-only origin/<default-branch>...HEAD`). Below 80, push the branch but open no PR. Check the count again before each push to an open PR. A waiver the user types lifts the rule for one PR. Reason: CodeRabbit reviews about 100 files per PR, with 1 cloud review and 3 local reviews per repo per hour. This beats a repo's PR-size guidance (see "Precedence" in `CLAUDE.md`).
