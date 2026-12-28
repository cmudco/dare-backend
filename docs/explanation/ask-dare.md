# Ask DARE

Ask DARE is the assistant behind the round button in the corner. It does two things: it answers when a
user asks, and it tells them when something happens to their work. The code is in `assistant/`,
`mcp/services/action_catalog.py` and `notifications/`.

It never changes anything itself. What it prepares is a card, and nothing happens until the user presses
the button on it. That holds in every chat: the
[interaction mode](tool-loop.md#3-interaction-modes) is for the model in a chat, not for Ask DARE.

## When a user asks

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/ask-dare/answers-dark.svg">
  <img alt="The model goes back and forth between the manual, quick lookups and the DARE MCP. Lookups answer at once; anything else is a card that waits for the user." src="../assets/ask-dare/answers-light.svg" width="620">
</picture>

A question runs through the same [tool loop](tool-loop.md) as a chat, for at most 6 rounds and 12 tool
calls. The model gets the question, the page the user is on, the last messages and what became of the
cards so far, and picks the next step itself. `ASSISTANT_MODEL_IDENTIFIER` names the model; the platform
pays for it.

| Tools | What they do | Where |
|---|---|---|
| `search_platform_docs` | Searches the user guide | The files under **Assistant knowledge sources** in the admin |
| Quick lookups, such as `list_my_files` | Read the user's own data | `ACCOUNT_TOOLS` in `assistant/services/account_tools.py` |
| `search_actions`, `run_action` | The DARE MCP: find an action, then run it | `mcp/services/action_catalog.py` |
| `propose_changes` | A plan of several changes on one card | `assistant/domain/change_plan.py` |
| `offer_next_steps`, `start_page_tour` | Tell the browser what to show | `ACCOUNT_TOOLS` |

How the model should work is in `assistant/domain/instructions.md`.

### The DARE MCP

An action is one endpoint of DARE's own REST API. `run_action` calls it inside the process with the user's
own access token, so permissions, validation and feature flags are the ones the app has.

**The list builds itself.** `mcp/services/action_catalog.py` reads the routes and their API description, so
a new endpoint needs no entry anywhere. Describe it as you would for the API docs:

```python
@extend_schema(request=None)
@action(detail=True, methods=["post"])
def archive(self, request, pk=None):
    """Put a project away without deleting it."""
```

After the next start Ask DARE finds it as `archive_project`. What it may do follows from the endpoint:

| Endpoint | In Ask DARE |
|---|---|
| `GET` | Answers at once |
| `POST`, `PATCH` | A card that waits for the user; a `PATCH` of fields gets an **Undo** |
| `DELETE`, `PUT`, or anything that speaks of deleting | Never, not even with a note |
| For admins, for files, without a description or a declared body | Left out |
| Inside something else, such as a hint on a card | Left out until it has a row of its own |

`mcp/domain/resources.py` lists the parts of DARE it may use. Accounts, payments, keys, admin and research
are not in it, and a new part needs one row there.

**Notes** say what the API cannot. They live in the app's `api/ask_dare.py`, by the name of the view's
method, and everything in them is optional:

```python
FOLDERS = {
    "partial_update": Note(
        name="rename_folder",
        does="Give a folder another name.",
        title="Rename the folder “{folder_id}”",
        button="Rename",
        inputs={"name": told("New name.", "New name", required=True)},
    ),
    "retrieve": NOT_OFFERED,
}
```

A note can add a price (`price_at`), a line on how far it reaches (`notice`), another way to undo it
(`flips`, `undone_by`), or better words for the model. Without one, the card shows the endpoint's
description and says that DARE can't tell whether it costs money or reaches other people. Notes matter:
the search finds actions by their words, and most descriptions in an API are written for developers.

`python manage.py ask_dare_endpoints` lists what is offered, what is left out and why, and what still has
to be described. `mcp/test_dare_actions.py` runs every action against the real API.

### Plans of changes

`propose_changes` holds what one API call cannot do or cannot undo exactly: folders, tags, projects,
graphs in chats, reading files again and new agents. Each type is one row in `SHAPES` and a pair of
functions in `HANDLERS`: one applies the change and writes down exactly what it changed, the other puts
only that back.

These are also the only deletes: files, chats and projects. They are soft and always have an **Undo**. A
card stores the id of what it was made for, so a second project of the same name is never touched.

### What strangers wrote

A shared prompt or a file can try to give the model orders. So nothing changes without a press, and the
card names every change and every thing it touches in DARE's own words. The model writes only the title of
a plan and what is new: a project's description, and an agent's with the reasons for its models. An answer
loads no pictures and links only to pages of the app.

## When something happens

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/ask-dare/news-dark.svg">
  <img alt="Files, workflows, chats and services send one piece of news each. What went well is a short pill, what needs the user is a card, and both are kept in Today." src="../assets/ask-dare/news-light.svg" width="620">
</picture>

The code that finishes some work calls one function, and every tab the user has open shows it.

| Event | Needs the user? | Ends when | Where |
|---|---|---|---|
| Files are read | No | It is read | `files/services/file_news.py` |
| Files could not be read | **See why** | No such file is left | |
| A scan needs approval | **Review cost** | No scan waits any more | |
| A graph is ready | No | It is read | `knowledge_graph/services/graph_news.py` |
| A graph waits for its price, or stopped | **Review cost**, **See why** | Work on it starts again | |
| A workflow or batch is finished | No | It is read | `workflows/services/run_news.py` |
| A workflow or batch stopped | **See why** | Its next run ends | |
| A workflow waits for a choice | **Choose** | The run moves on | |
| A reply or something it made is ready, and the chat is not open | No | It is read | `conversations/services/reply_news.py` |
| A reply failed, or the chat waits for its next step | **See why**, **Review it** | The chat goes on | |
| A tool needs approval | **Review it** | It is answered, or the reply ends | |
| A connected service signed the user out or did not answer | **Connect again**, **Check it** | It is connected again or removed | `mcp/services/connection_news.py` |
| The DARE wallet drops below $1 | **Open wallet** | It is filled | `billing/wallet_news.py` |
| A group member reached their spending limit | **Raise limit** | It is raised, or they left | `billing/limit_alerts.py` |
| A model in a workflow or agent is removed or will be | **Choose a model** | No step, or no newer version of the agent, uses it any more | `conversations/services/llm_deletion_service.py` |
| Someone shared something, or the team answered feedback | No | It is read | `sharing/services/sharing_service.py`, `conversations/admin.py` |

Deleting what the news is about ends it too.

### Sending news

```python
announce(announce_graph, graph)
```

- `notify()` tells the user; `notify_problem()` says only what went wrong, because finding out why is Ask
  DARE's job.
- `action_label` names the one step that only the user can take. News with a label, or about a problem,
  waits for them until it is dealt with.
- `key=occurrence(name)` names the news after its subject, such as `graph:12`. `settle(user_id, name)`
  ends everything under that name, so the code that moves the subject on need not know what was said.
- `announce()` sends after the commit, and the work goes on if telling fails.

Work that a restart cut off says so as well: `core/scheduler.py` looks every five minutes for workflow
runs, graphs and replies whose process is gone, and `core/services/ingestion_reconciliation.py` does it
for files. A new version of an earlier reply is the exception: the earlier text stays, and nobody is told.

### Suggestions

`assistant/services/suggestion_service.py` looks at the page a user opens and at what they have, for
example documents that make a chat expensive, a folder that could be a graph, or a question that several
chats began with. The rules are plain queries, no model runs; whether two first questions are the same is
compared by the database, word for word. `PAGE_RULES` says which page raises what.

A suggestion ends when it is no longer true. **Not now** rests it for 30 days, and each kind can be turned
off for good. Most suggestions are about one thing, such as one graph. An idea, such as "make this an
agent", has the subject `all` and rests as a whole, so the next page does not repeat it with another
example. Sorting files or chats comes back 3 days after a yes, because new ones keep arriving. A tour is
offered once. Someone who asks Ask DARE for suggestions gets those of every page, wherever they are, also
the ones put off or turned off.
