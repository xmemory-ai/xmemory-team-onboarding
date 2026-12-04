<p><img src="logo/xmemory.svg" alt="xmemory" width="72"></p>

# xmemory team onboarding

Analyze a team's repositories, decide with the team what its memory should keep, then create and seed that memory in xmemory. Two agent skills do the work, in Claude Code, Codex, Cursor or OpenCode, from this checkout.

1. **Analyze.** Run `/xmemory-analyze-repos` from this repository (`/xmemory-analyze-repos --team <team> <GitHub repository> ...` names the team and repositories up front, as `owner/repo`, a URL, or a local checkout of one; `$xmemory-analyze-repos` in Codex). It starts one local session server (Python 3.9+ standard library; Git required, and `gh` or `ssh` signed in to each repository's GitHub host, including a GitHub Enterprise host) and opens a page that first asks which team you are onboarding. The team's page (`/t/<team>/`) is where you add its repositories and watch each analysis step; Next shows the interview served live, saving every decision into `tmp/xmemory-analyze-repos/teams/<team>/session.json`. Every proposed memory starts as Keep; skip what should not be remembered and answer the few fact checks. Runs go to ignored `output/step/xmemory-analyze-repos/<team>/<run-id>/` with a self-contained `report.html`. Running the skill again resumes the team's session; "Start from scratch" begins a new run for that team only. Step 1 does not need xmemcli or an xmemory account. It ends by suggesting step 2.
   Several teams can be onboarded from the same checkout, each in its own browser tab. One agent conversation serves them all, a task at a time; a second conversation only makes it faster.
2. **Prepare memory.** Under Next step, copy the command into your coding agent, or press "Run step 2 in the agent" to hand it to the agent serving the session. It runs `/xmemory-prepare-memory` with the team and its decisions. Step 2 first checks that `uvx xmemcli@latest` runs, asks where the team's memory goes (suggesting where xmemcli last signed in from this folder, else `https://api.xmemory.ai`), and checks that xmemcli is signed in there; if it is not, it gives you the sign-in command to run yourself, and the key lands in the ignored `.xmemrc.json`. It writes `output/step/xmemory-prepare-memory/<team>/<run-id>/`: the seed entries, a vendor-neutral `knowledge-model.yaml` and its XMD export `xmd-schema.yml`. Then, through `uvx xmemcli@latest`, it validates the schema until the server accepts it, tests it on a trial instance seeded in structured writes of 50 and read back, and creates and seeds the team's instance from the tested schema. Everything it sent is recorded in the run's `instance.json` and shown on its `report.html`.

The component map on each report is laid out by [nodelinkviz](.skills/xmemory-analyze-repos/nodelinkviz/README.md), a Rust layered orthogonal layout compiled to WebAssembly and inlined into the page, so the report stays one offline file.

Requirements: `python3` with `jsonschema` and `pyyaml` for the renderers (`pip install -r .skills/xmemory-analyze-repos/scripts/requirements.txt`), `uv` for `uvx xmemcli@latest`, and `cloc` for the code counts.

## Where the memory goes

Step 2 works with your own account at the URL you confirm when it starts. It suggests `XMEM_API_URL`, then the `.xmemrc.json` origin, then an optional `xmemory-deployment.json` in this folder (`name`, `api_url`, `console_url`, `mcp_url`; no credential), then `https://api.xmemory.ai`. To sign in ahead of time (interactive):

```sh
uvx xmemcli@latest --api-url https://api.xmemory.ai auth login
```

The workspace keeps one `.xmemrc.json`, so one origin is signed in at a time; a local stack is `--api-url http://localhost:8000`.

The step 2 page repeats the rest for rerunning or resuming by hand:

```sh
python3 .skills/xmemory-prepare-memory/scripts/instance.py --api-url "<the confirmed URL>" check "output/step/xmemory-prepare-memory/<TEAM>/<RUN_ID>"
python3 .skills/xmemory-prepare-memory/scripts/instance.py validate "output/step/xmemory-prepare-memory/<TEAM>/<RUN_ID>"
python3 .skills/xmemory-prepare-memory/scripts/instance.py create "output/step/xmemory-prepare-memory/<TEAM>/<RUN_ID>" --role trial --name "<team> memory"
python3 .skills/xmemory-prepare-memory/scripts/instance.py seed "output/step/xmemory-prepare-memory/<TEAM>/<RUN_ID>" --role trial
python3 .skills/xmemory-prepare-memory/scripts/instance.py probe "output/step/xmemory-prepare-memory/<TEAM>/<RUN_ID>" --role trial "<question>"
python3 .skills/xmemory-prepare-memory/scripts/instance.py create "output/step/xmemory-prepare-memory/<TEAM>/<RUN_ID>" --role final --name "<team> memory"
python3 .skills/xmemory-prepare-memory/scripts/instance.py seed "output/step/xmemory-prepare-memory/<TEAM>/<RUN_ID>" --role final
python3 .skills/xmemory-prepare-memory/scripts/instance.py delete-trial "output/step/xmemory-prepare-memory/<TEAM>/<RUN_ID>"
```

`instance.py` sends each batch under `seed/` (at most 50 mutations) as one `uvx xmemcli@latest write --mutations-file`, stops at the first refusal and resumes there on the next run, creates the final instance only from a schema and seed the trial took whole and answered from, and never replaces it. Deleting an instance needs a person at a terminal.

## In a sandboxed agent

Step 1 runs in an agent's sandbox, such as Claude Code's, given `github.com` and `api.github.com` (and a GitHub Enterprise host the repositories name). There, `gh` stays signed in but cannot verify TLS on macOS (`x509: OSStatus -26276`), and ssh cannot reach GitHub. Git may have no credential helper while `gh` is authenticated, including by `GH_TOKEN`. The session's noninteractive HTTPS Git check (`git ls-remote`, which decides whether a repository queues) passes a host-scoped credential helper for that call only: `credential.helper` is cleared, then `gh auth git-credential` is set for that repository's `https` host (and its port, when it is not 443). The token is offered to that host and not to any other, the helper needs no network, and nothing is written into Git's config. A private repository then queues. Clone it over HTTPS with the same host-scoped helper; ssh cannot reach GitHub in that sandbox. The access check sends `gh`'s token from Python when `gh`'s own request fails that way, and only to that host's API origin: a redirect, a later page, or any other host is not given the token. A `*.ghe.com` host is Enterprise Cloud with data residency: its API is `https://api.<host>` and its token is `GH_TOKEN`, as for github.com. Any other host is Enterprise Server, `https://<host>/api/v3`, with `GH_ENTERPRISE_TOKEN`. `--paginate` joins REST pages; on `graphql` it is refused, because that query pages with its own cursor. An error from the API names the HTTP status and drops a token the body echoes. The analysis then reads pull requests, reviews and branch rules through `.skills/xmemory-analyze-repos/scripts/github_api.py`, which takes `gh api`'s arguments for reading. It also leaves out the `Connection: close` urllib sends, since the sandbox's proxy otherwise cuts answers at 16 KiB. The page does not open by itself there: open the URL `start` prints.

## Tests

```sh
python3 -B -m unittest discover -s .skills/xmemory-analyze-repos/scripts -p 'test_*.py'
python3 -B -m unittest discover -s .skills/xmemory-prepare-memory/scripts -p 'test_*.py'
```

`test_reconnect.cjs` drives the live page in a browser and needs Playwright (`PLAYWRIGHT_MODULE=/path/to/playwright node .skills/xmemory-analyze-repos/scripts/test_reconnect.cjs`).
