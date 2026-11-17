# Project memory

Per-project, structured memory (`brok/agent/project_memory.py`), separate from the general memory.

* One JSON file per project folder (keyed by the resolved path); projects never see each other's entries.
* Entry: type (`decision`, `library`, `architecture`, `constraint`, `workaround`, `failed_approach`, `important_test`,
  `note`), title, text, **why**, tags, timestamps, status (`active` / `corrected` / `superseded`), `approved` (a human
  confirmed it) and full edit history.
* Add, update, search, **mark as incorrect** (old text stays in history), supersede, remove – in the Project
  Intelligence window or via the API.
* Text that looks like a secret (API key, token, password) is refused and never stored.
* Retrieval is relevance-scored (title/body/tags, constraint & failed-approach boost, recency) and budgeted;
  only the few matching entries are added to a task, not the whole store.
* Failed fix attempts are stored automatically after an unresolved failure; decisions are stored only when you confirm them.
