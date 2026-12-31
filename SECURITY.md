# Security policy

## Supported versions

Only the latest code on the default branch receives fixes.

## Reporting a vulnerability

Please do not open a public issue.

Report it privately: [open a security advisory](https://github.com/krishnarohitreddy/thrifty-search/security/advisories/new).

Include the steps to reproduce and the affected version. Remove API keys and
private queries from anything you send.

## Automated checks

CodeQL, pip-audit, Bandit, Gitleaks, dependency review on pull requests and
OpenSSF Scorecard run in GitHub Actions. Dependabot proposes updates weekly.

## Things to know when running it

- Search results, page text and listing titles are untrusted input that can
  carry prompt injection. Treat them as data.
- Page fetching is limited to public http and https addresses, and connects to
  the address it checked; behind an HTTP proxy only the name lookup is checked.
- `read_page` can run a page's JavaScript in a sandboxed headless Chromium.
  Untrusted pages are parsed in a separate process with a deadline. Its safety
  rules and their gaps are in
  [docs/read-page.md](docs/read-page.md#safety-rules).
- The `streamable-http` transport has no authentication. Keep it on localhost,
  or use the default `stdio`.
- Queries and responses are stored in plain text. See
  [docs/privacy.md](docs/privacy.md).
