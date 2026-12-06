# Things 3 MCP Server

Read, search, analyze and bulk-create tasks in [Things 3](https://culturedcode.com/things/) from Claude or any other MCP client on macOS.

> **This is a fork of [drjforrest/mcp-things3](https://github.com/drjforrest/mcp-things3).** The original no longer installs or runs with current dependencies, and its list tools always return empty results. This fork fixes both and adds Logbook, list and project views, bulk creation, and much faster reads. See [What this fork changes](#what-this-fork-changes).

## Features

- **View any list**: Inbox, Today, Upcoming, Anytime, Someday and Logbook, with each to-do's project, area, due date, scheduled date, completion date and tags
- **Review what you finished**: read the Logbook for the last N days
- **Browse projects**: all open projects grouped by area, or the open to-dos in one project
- **Search**: match titles and notes across open, completed and canceled to-dos
- **Create**: single to-dos and projects with notes, dates, tags, checklists, and a target project or heading
- **Bulk create**: a whole project with headings and to-dos, or many to-dos across existing lists, in one call. Project and area names are checked first, and every new item is confirmed afterwards
- **Complete**: mark a to-do done by its title

## Requirements

- macOS with Things 3 installed and running
- Python 3.10 or later
- [uv](https://docs.astral.sh/uv/) (recommended) or pip

## Installation

1. Clone this fork and install its dependencies:

   ```bash
   git clone https://github.com/mkopani/mcp-things3.git
   cd mcp-things3
   uv sync
   ```

   This creates the server command at `.venv/bin/mcp-server-things3`. Use its absolute path in the steps below, because MCP clients don't run from your shell and won't find it on your `PATH`. Print it with:

   ```bash
   echo "$PWD/.venv/bin/mcp-server-things3"
   ```

   Without uv: `python3 -m venv .venv && .venv/bin/pip install -e .`

2. Register the server with your client.

   **Claude Code** (CLI, desktop app and IDE extensions), available in every project:

   ```bash
   claude mcp add -s user things3 -- "$PWD/.venv/bin/mcp-server-things3"
   ```

   **Claude Desktop**: add this to `~/Library/Application Support/Claude/claude_desktop_config.json`, using your own absolute path:

   ```json
   {
     "mcpServers": {
       "things3": {
         "command": "/Users/you/mcp-things3/.venv/bin/mcp-server-things3",
         "args": []
       }
     }
   }
   ```

3. Restart the client so it starts the server.

4. In Things, make sure **Settings → General → Enable Things URLs** is on. The create tools need it.

5. The first time a tool runs, macOS asks whether your client may control Things 3. Click **OK**. If you declined by mistake, turn it back on under **System Settings → Privacy & Security → Automation**.

Check that it works by asking Claude "show my Things inbox".

### Updating

```bash
cd mcp-things3
git pull
uv sync
```

Then restart your client.

## Example prompts

- "What's on my Today list, and which projects are those in?"
- "What did I complete this week? Group it by area."
- "Show my projects by area."
- "What's left in my Trip to Lisbon project?"
- "Find everything I've done about the car, including completed tasks."
- "Create a project called Move apartments in Home, with headings Before, Moving day and After, and these tasks under them: …"
- "Add these five tasks to my Errands project."

## Tools

### Reading

| Tool | What it returns | Parameters |
|---|---|---|
| `view-list` | To-dos in a built-in list | `list` (required): `Inbox`, `Today`, `Upcoming`, `Anytime`, `Someday` or `Logbook`. `days`: Logbook only, items completed in the last N days (default 7). `limit`: at most this many items, newest first for the Logbook |
| `view-project` | Open to-dos in one project | `project` (required): exact project name. An unknown name returns the list of open projects |
| `view-projects` | All open projects, grouped by area | none |
| `view-inbox` | Inbox to-dos (shortcut for `view-list` with `Inbox`) | none |
| `view-todos` | Today to-dos (shortcut for `view-list` with `Today`) | none |
| `search-things3-todos` | To-dos whose title or notes contain the text, open ones first, then completed and canceled ones, newest first | `query` (required). `include_completed`: also search the Logbook (default true). `completed_limit`: at most this many completed matches (default 50) |

Every to-do shows only the fields that are set: project, area, due date, scheduled ("When") date, completion or cancellation date, and tags. Completed projects in the Logbook are marked `[project]`.

### Creating and completing

| Tool | What it does | Parameters |
|---|---|---|
| `create-things3-bulk` | Creates many items in one call (at most 250) | `project`: a new project with `title`, `notes`, `area`, `when`, `deadline`, `tags` and `todos`. `todos`: to-dos for existing lists, each with an optional `list` (project or area name) and `heading`. Give either or both |
| `create-things3-todo` | Creates one to-do | `title` (required), `notes`, `when`, `deadline`, `checklist`, `tags`, `list`, `heading` |
| `create-things3-project` | Creates one empty project | `title` (required), `notes`, `area`, `when`, `deadline`, `tags` |
| `complete-things3-todo` | Marks the first open to-do whose title contains the text as complete, checking Today, then the Inbox, then everything else | `title` (required) |

Each to-do in a bulk call takes `title` (required), `notes`, `when` (`today`, `tomorrow`, `evening`, `anytime`, `someday` or `YYYY-MM-DD`), `deadline` (`YYYY-MM-DD`), `tags`, `checklist` and `heading`. Within a new project, headings are created in the order they're first used.

Bulk example:

```json
{
  "project": {
    "title": "Trip to Lisbon",
    "area": "Home",
    "todos": [
      {"title": "Book flights", "heading": "Before"},
      {"title": "Pack", "heading": "Before", "checklist": ["Passport", "Adapter"]},
      {"title": "Visit Belém", "heading": "During"}
    ]
  },
  "todos": [{"title": "Ask for time off", "list": "Work"}]
}
```

## Limitations

- **Headings and checklists can be created but not read.** Things' AppleScript interface doesn't expose them, so listings don't show which heading a to-do is under or its checklist items.
- **No editing.** Apart from marking complete, existing to-dos can't be rescheduled, moved or retagged.
- **Tags must already exist.** Things ignores tags that don't exist yet instead of creating them.
- **`complete-things3-todo` matches on part of a title.** A short query can complete the wrong to-do, so use a distinctive part of the title.
- **Only `create-things3-bulk` checks names.** The single-item create tools send a misspelled project or area straight to Things, which files the item in the Inbox.
- **Long Logbook ranges are slow.** About a week of history (~50 items) takes around 5 seconds. Reading Things' database directly would be faster, but macOS only allows that with Full Disk Access, which this server doesn't ask for.

## How it works

- **Reading** uses AppleScript. Each read fetches every to-do's properties in a single call and uses the JSON copy of each to-do that Things includes in them. That's far faster than asking for each field separately: a 139-item list takes about 1.5 seconds instead of over two minutes.
- That JSON field is undocumented (Things names it `_private_experimental_ json`). If a Things update removes it, the server automatically falls back to reading one property at a time, which gives the same results more slowly.
- **Creating** uses the Things URL scheme: `things:///add` and `things:///add-project` for single items, and `things:///json` for bulk. The URL scheme gives no reply, so the bulk tool confirms each new item by reading it back.

Code layout:

- `src/mcp_server_things3/server.py`: tool definitions, request handling and output formatting
- `src/mcp_server_things3/applescript_handler.py`: all AppleScript reads, plus the complete action

## Troubleshooting

- **The tools don't show up in Claude.** Check that the configured command path is absolute and exists, then restart the client. In Claude Code, `claude mcp get things3` shows the server's status.
- **"Things3 is not available"**: start Things 3 and try again.
- **"Failed to execute AppleScript" or "Not authorized to send Apple events"**: allow your client to control Things 3 under **System Settings → Privacy & Security → Automation**.
- **Created items never appear**: turn on **Enable Things URLs** in Things' General settings.
- **Server logs**: the server logs to stderr. Claude Desktop saves it to `~/Library/Logs/Claude/mcp-server-things3.log`.

## Development

```bash
uv sync
uv run mcp-server-things3   # runs the server on stdio; stop it with Ctrl-C
```

There are no automated tests. `test_things3.py` comes from the original repository. It's an interactive menu that sends URLs and AppleScript to Things directly rather than going through this server, and its create options add real items to your Things.

## What this fork changes

Compared with the original repository:

**Fixes**
- Installs again. It requires Python 3.10 or later, which `mcp` needs, and pins `mcp` to 1.x, because 2.x removed the API this server uses.
- The server starts. The original command returned without running it.
- The list, search and project tools return your to-dos instead of always coming back empty.
- Errors are reported to the client instead of being printed into the protocol stream.

**Additions**
- `view-list` for every built-in list, including the Logbook with completion dates
- `view-project` for one project's to-dos
- `create-things3-bulk`, with name checks and confirmation
- Search includes completed and canceled to-dos
- Results show each to-do's project and area, and `view-projects` groups projects by area
- Much faster reads (see [How it works](#how-it-works))

## License

MIT. See [LICENSE](LICENSE). The original repository's README states MIT but ships no license file; this fork adds one covering both the original work and the fork's changes.
