# UNMAINTAINED — unofficial Open WebUI fork

> [!WARNING]
> **No support, security updates or upstream sync promised.** This is a personal fork, not an official release. For a maintained installation use [upstream Open WebUI](https://github.com/open-webui/open-webui).

**Settings → Fork Settings** (`/settings/fork`) contains the per-account overrides. Each defaults on. Turn any off to use the corresponding upstream behavior. Hard-refresh other open clients after changes.

- **Chat controls in the right sidebar.** Use the sliders at the top right of a chat. The panel stays open alongside wide chats and remembers its width. Narrow panes use a drawer. Click **Default** beside Temperature or another parameter to override it; remove an override with ×. Merely opening the panel changes nothing. The separate Tabs button and any model-specific shortcuts remain available. Embedded composers without a chat header keep the pop-up.
- Classic navigation, Pin/Unpin from the current chat menu, and Escape protection. With Escape protection on, Stop remains available beside Send while you compose a follow-up. Stop does not submit the draft.
- Titles from the first prompt and again from the completed first turn. The second pass adds a model call when automatic titles are enabled.
- Sequential queues in saved personal chats: one message per turn, including after the browser closes. Reorder, edit, clear, pause or resume. Stop also holds pending work. Leave upstream message queuing enabled. Resolve pending approvals before resuming. Drain or clear paused queues before switching modes: upstream can combine prompts and interrupt a running agent.
- Server-synced unsent drafts for New Chat and saved personal chats: the server now receives text **before you press Send**. Only completed, account-owned uploads sync; local files, inline images, temporary chats, and embedded composers do not. Disable before typing if you prefer browser-only drafts. Turning sync off does not erase existing saved drafts.
- Live sidebar activity with elapsed time, queue counts, unread and failure indicators, plus an active filter.
- **Navigate assistant replies.** The floating arrows step between reply starts on the visible branch. Turn off to restore Scroll to bottom.

**Scope:** Keep changes tied to the switches above, safe handling of existing data, pip migration and automated releases. Leave general optimizations, provider-specific behavior and agent lifecycle changes upstream unless a requested feature depends on them. Turning a switch off must not authorize parked work or erase saved drafts.

**[Install from pip or roll back](MIGRATION.md)** · [Wheel releases](https://github.com/Jefferderp/open-webui/releases) · [Builds](https://github.com/Jefferderp/open-webui/actions/workflows/queue-release.yml)

The `queue` branch is the fork. [FORK_VERSION](FORK_VERSION) gives the upstream version plus the fork revision. GitHub Actions checks the latest stable upstream GitHub Release daily at 06:23 UTC and on manual `maintenance` runs. It tries a non-forced merge, keeps this fork’s `.github` directory, and starts each new base at `+queue.1`. For a fork-only release, increment the revision and push to `queue`.

Actions builds the wheel and tests a pip upgrade from the matching PyPI version before pushing an automatic merge and publishing to GitHub Releases. Conflicts outside `.github` or failed checks stop the update. Review failed runs, merge manually if needed, retain the fork workflows and set `FORK_VERSION` to match `package.json`. Reruns skip published versions. Automated releases trust upstream code, are not manually reviewed, and never install themselves or publish to PyPI.

On the first idle check and every 30 UTC calendar days from the last [successful audit commit](.github/release-audit.md), Actions verifies the published wheel and records the result. Failures leave the clock unchanged and retry on the next idle daily check. These reports help keep scheduled Actions active. For a manual check without publishing, choose `audit` (record only if due) or `verify` (always check, never commit).

The original README below describes upstream, not how to install this fork.

---

<h2>Open WebUI</h2>

<p>Open WebUI is <a href="https://docs.openwebui.com/"><strong>a home for AI</strong></a>: an extensible, easy-to-use, self-hosted platform built to run entirely offline. Connect local models through Ollama, use OpenAI-compatible APIs for local and cloud models, or add agents through <a href="https://docs.openwebui.com/features/open-terminal/agents">Agent Client Protocol (ACP)</a>.</p>

[English](README.md) |
[简体中文](README.zh.md) |
[繁體中文](README.zht.md) |
[한국어](README.ko.md) |
[Deutsch](README.de.md) |
[Español](README.es.md) |
[Français](README.fr.md) |
[Italiano](README.it.md) |
[Dansk](README.da.md) |
[日本語](README.ja.md) |
[Polski](README.pl.md) |
[Русский](README.ru.md) |
[Bosanski](README.bs.md) |
[العربية](README.ar.md) |
[Norsk](README.no.md) |
[Português (Brasil)](README.br.md) |
[ไทย](README.th.md) |
[Türkçe](README.tr.md) |
[Українська](README.uk.md) |
[বাংলা](README.bn.md) |
[Ελληνικά](README.gr.md) |
[Tiếng Việt](README.vi.md)

[![Open WebUI Demo](https://cdn.openwebui.com/open-webui-demo.gif)](https://docs.openwebui.com/)

![GitHub stars](https://img.shields.io/github/stars/open-webui/open-webui?style=social)
![GitHub forks](https://img.shields.io/github/forks/open-webui/open-webui?style=social)
![GitHub watchers](https://img.shields.io/github/watchers/open-webui/open-webui?style=social)
![GitHub repo size](https://img.shields.io/github/repo-size/open-webui/open-webui)
![GitHub language count](https://img.shields.io/github/languages/count/open-webui/open-webui)
![GitHub top language](https://img.shields.io/github/languages/top/open-webui/open-webui)
![GitHub last commit](https://img.shields.io/github/last-commit/open-webui/open-webui?color=red)
[![Discord](https://img.shields.io/badge/Discord-Open_WebUI-blue?logo=discord&logoColor=white)](https://discord.gg/5rJgQTnV4s)
[![](https://img.shields.io/static/v1?label=Sponsor&message=Support&logo=GitHub&color=%23fe8e86)](https://github.com/sponsors/open-webui)

[Explore Open WebUI →](https://docs.openwebui.com/)

### Installation

#### Python

```bash
# With uv installed (macOS/Linux)
DATA_DIR=~/.open-webui uvx --python 3.12 open-webui@latest serve

# Or install and run with pip (Python 3.12)
pip install open-webui
open-webui serve
```

Then open [http://localhost:8080](http://localhost:8080).

#### Docker

```bash
docker run -d -p 3000:8080 --add-host=host.docker.internal:host-gateway -v open-webui:/app/backend/data --name open-webui --restart always ghcr.io/open-webui/open-webui:main
```

Then open [http://localhost:3000](http://localhost:3000).

| Image tag | Includes                                                                                 |
| --------- | ---------------------------------------------------------------------------------------- |
| `:main`   | Standard image with local AI dependencies                                                |
| `:slim`   | Lightweight image using external services for embeddings, document extraction, and voice |
| `:cuda`   | Open WebUI with CUDA acceleration                                                        |
| `:ollama` | Open WebUI bundled with Ollama                                                           |
| `:dev`    | Latest development build                                                                 |

Add these options to `docker run` before the image name as needed:

| Option                                               | Purpose                                                                                  |
| ---------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| `-e OLLAMA_BASE_URL=http://your-ollama-server:11434` | Connect to Ollama on another server                                                      |
| `-e OPENAI_API_KEY=your_secret_key`                  | Set your OpenAI API key                                                                  |
| `-e HF_HUB_OFFLINE=1`                                | Disable Hugging Face model downloads for offline use                                     |
| `--gpus all`                                         | Enable Nvidia GPU access for `:cuda` or `:ollama`; requires the Nvidia Container Toolkit |

See the [Docker installation guide](https://docs.openwebui.com/getting-started/quick-start/) for setup instructions and configuration options.

#### Desktop App

[Download the native desktop app](https://github.com/open-webui/desktop) for macOS, Windows, and Linux.

[Read the docs →](https://docs.openwebui.com/getting-started/)

### Ecosystem

- [Open Terminal](https://github.com/open-webui/open-terminal) / [Terminals (Enterprise)](https://github.com/open-webui/terminals): The action layer that turns Open WebUI into a full agent harness, with enterprise orchestration for per-user workspaces.
- [Knowledge Base Sync (oikb)](https://github.com/open-webui/oikb): Mirror folders, repos, buckets, and wikis into Open WebUI Knowledge Bases with incremental sync.
- [Open WebUI Computer](https://github.com/open-webui/computer): Your computer in any browser: files, editor, terminal, git, and optional AI agents, running on your real machine.

See the [ecosystem documentation](https://docs.openwebui.com/ecosystem/) for details.

### Troubleshooting and Updates

See the [troubleshooting guide](https://docs.openwebui.com/troubleshooting/) for connection issues and the [updating guide](https://docs.openwebui.com/getting-started/updating) to update your installation.

### Documentation

See the [docs](https://docs.openwebui.com/) for configuration and usage, and the [roadmap](https://docs.openwebui.com/roadmap/) for planned work.

For Docker Compose, Kubernetes, and other setups, see the [installation docs](https://docs.openwebui.com/getting-started/).

### Support

[Open an issue](https://github.com/open-webui/open-webui/issues) or [start a discussion](https://github.com/open-webui/open-webui/discussions).

Find us on [Reddit](https://www.reddit.com/r/OpenWebUI/), [X](https://x.com/OpenWebUI), and [Discord](https://discord.gg/5rJgQTnV4s).

### Security

Report vulnerabilities privately through [GitHub security advisories](https://github.com/open-webui/open-webui/security). Security reports are accepted only through GitHub.

### Star History

<a href="https://star-history.com/#open-webui/open-webui&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=open-webui/open-webui&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=open-webui/open-webui&type=Date" />
    <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=open-webui/open-webui&type=Date" />
  </picture>
</a>

#### License

Includes code under the Open WebUI License, which requires preserving the Open WebUI branding, and prior contributions under their original licenses. See [LICENSE](./LICENSE) and [LICENSE_HISTORY](./LICENSE_HISTORY) for terms and history.

[Enterprise](https://docs.openwebui.com/enterprise) · [Careers](https://careers.openwebui.com/) · [Sponsor](https://github.com/sponsors/open-webui)

Created by [Timothy Jaeryang Baek](https://github.com/tjbck).
