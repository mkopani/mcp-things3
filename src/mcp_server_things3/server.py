import asyncio
import json
import logging
import subprocess
import sys
from urllib.parse import quote

import mcp.types as types
from mcp.server import Server, NotificationOptions
from mcp.server.models import InitializationOptions
import mcp.server.stdio

# Handle both relative and absolute imports
try:
    from .applescript_handler import AppleScriptHandler
except ImportError:
    from applescript_handler import AppleScriptHandler

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize the server
server = Server("mcp-server-things3")

class XCallbackURLHandler:
    """Handles x-callback-url execution for Things3."""

    @staticmethod
    def build_url(base_url: str, params: dict) -> str:
        """
        Builds a properly encoded x-callback-url.
        """
        if not params:
            return base_url
        
        encoded_params = []
        for key, value in params.items():
            if value is not None:
                # Handle list values (like tags)
                if isinstance(value, list):
                    value = ",".join(str(v) for v in value)
                # Use quote() instead of quote_plus() - Things3 prefers %20 over +
                encoded_params.append(f"{key}={quote(str(value), safe='')}")
        
        return f"{base_url}?{'&'.join(encoded_params)}"

    @staticmethod
    def call_url(url: str) -> str:
        """
        Executes an x-callback-url using the 'open' command.
        """
        try:
            result = subprocess.run(
                ['open', url],
                check=True,
                capture_output=True,
                text=True
            )
            return result.stdout
        except FileNotFoundError:
            logger.error("'open' command not found")
            raise RuntimeError("Failed to execute x-callback-url: 'open' command not found")
        except subprocess.CalledProcessError as e:
            logger.error(f"Failed to execute x-callback-url: {e}")
            raise RuntimeError(f"Failed to execute x-callback-url: {e}")
    
    @staticmethod
    def validate_things3_available() -> bool:
        """
        Check if Things3 is available on the system.
        """
        try:
            result = subprocess.run(
                ['osascript', '-e', 'tell application "System Events" to exists application process "Things3"'],
                check=True,
                capture_output=True,
                text=True
            )
            return result.stdout.strip() == "true"
        except subprocess.CalledProcessError:
            return False

def display_date(iso: str) -> str:
    """'2026-12-05T00:00:00' -> '2026-12-05'; keeps the time when it isn't midnight."""
    date, _, time = iso.partition("T")
    return date if time in ("", "00:00:00") else f"{date} {time[:5]}"


STATUS_ICONS = {"completed": "✅", "canceled": "❌", "open": "⏳"}


def format_todo(todo: dict, bullet: str = "•") -> str:
    """Format a todo as one line, listing only the fields that are set."""
    title = todo.get("title", "").strip() or "Untitled Todo"
    if todo.get("kind") == "project":
        title += " [project]"
    finished_label = "Canceled" if todo.get("status") == "canceled" else "Completed"
    details = [
        f"{label}: {display_date(value) if is_date else value}"
        for key, label, is_date in [
            ("project", "Project", False),
            ("area", "Area", False),
            ("due_date", "Due", True),
            ("when", "When", True),
            ("completed", finished_label, True),
            ("tags", "Tags", False),
        ]
        if (value := todo.get(key, "").strip())
    ]
    return f"{bullet} {title}" + (f" ({', '.join(details)})" if details else "")


def format_todo_list(header: str, todos: list, empty: str, show_status: bool = False) -> list[types.TextContent]:
    if not todos:
        return [types.TextContent(type="text", text=empty)]
    lines = [header]
    for todo in todos:
        bullet = STATUS_ICONS.get(todo.get("status"), "•") if show_status else "•"
        lines.append(format_todo(todo, bullet=bullet))
    return [types.TextContent(type="text", text="\n".join(lines))]


BUILT_IN_LISTS = ["Inbox", "Today", "Upcoming", "Anytime", "Someday", "Logbook"]
# Things' JSON command accepts at most 250 items per call.
MAX_BULK_ITEMS = 250

TODO_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "notes": {"type": "string"},
        "when": {"type": "string", "description": "today, tomorrow, evening, anytime, someday, or a date (YYYY-MM-DD)"},
        "deadline": {"type": "string", "description": "YYYY-MM-DD"},
        "tags": {"type": "array", "items": {"type": "string"}, "description": "Existing tag names; Things ignores unknown tags"},
        "checklist": {"type": "array", "items": {"type": "string"}},
        "heading": {"type": "string", "description": "Heading to file the to-do under"},
    },
    "required": ["title"],
}


def bulk_todo_item(todo: dict, list_name: str = "") -> dict:
    """A to-do in the format of Things' JSON command."""
    attributes = {k: todo[k] for k in ("title", "notes", "when", "deadline", "tags") if todo.get(k)}
    if todo.get("checklist"):
        attributes["checklist-items"] = [
            {"type": "checklist-item", "attributes": {"title": item}} for item in todo["checklist"]
        ]
    if list_name:
        attributes["list"] = list_name
        if todo.get("heading"):
            attributes["heading"] = todo["heading"]
    return {"type": "to-do", "attributes": attributes}


def build_bulk_items(project: dict | None, todos: list) -> list:
    """
    Turn the bulk tool's arguments into Things JSON items. A project's to-dos go in
    first-appearance order of their headings, since in Things a to-do belongs to the
    heading listed before it.
    """
    items = []
    if project:
        project_todos = project.get("todos", [])
        ordered = [bulk_todo_item(t) for t in project_todos if not t.get("heading")]
        for heading in dict.fromkeys(t["heading"] for t in project_todos if t.get("heading")):
            ordered.append({"type": "heading", "attributes": {"title": heading}})
            ordered += [bulk_todo_item(t) for t in project_todos if t.get("heading") == heading]
        attributes = {k: project[k] for k in ("title", "notes", "area", "when", "deadline", "tags") if project.get(k)}
        attributes["items"] = ordered
        items.append({"type": "project", "attributes": attributes})
    items += [bulk_todo_item(t, t.get("list", "")) for t in todos]
    return items


def count_bulk_items(items: list) -> int:
    return sum(1 + count_bulk_items(i["attributes"].get("items", [])) for i in items)


@server.list_tools()
async def handle_list_tools() -> list[types.Tool]:
    """
    List available Things3 tools.
    """
    return [
        types.Tool(
            name="view-inbox",
            description="View all todos in the Things3 inbox",
            inputSchema={
                "type": "object",
                "properties": {},
                "additionalProperties": False
            },
        ),
        types.Tool(
            name="view-projects",
            description="View all projects in Things3",
            inputSchema={
                "type": "object",
                "properties": {},
                "additionalProperties": False
            },
        ),
        types.Tool(
            name="view-todos",
            description="View all todos in Things3",
            inputSchema={
                "type": "object",
                "properties": {},
                "additionalProperties": False
            },
        ),
        types.Tool(
            name="view-list",
            description=(
                "View the to-dos in a built-in Things3 list, with project, area, dates and tags. "
                "For the Logbook, use `days` to limit to recently completed items."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "list": {"type": "string", "enum": BUILT_IN_LISTS},
                    "days": {"type": "integer", "minimum": 1, "description": "Logbook only: items completed in the last N days (default 7)"},
                    "limit": {"type": "integer", "minimum": 1, "description": "Return at most this many items, newest first for the Logbook"},
                },
                "required": ["list"],
                "additionalProperties": False
            },
        ),
        types.Tool(
            name="view-project",
            description="View the open to-dos in a Things3 project",
            inputSchema={
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Exact project name"},
                },
                "required": ["project"],
                "additionalProperties": False
            },
        ),
        types.Tool(
            name="create-things3-bulk",
            description=(
                "Create many items in Things3 in one call: optionally a new project with "
                "to-dos grouped under headings, and/or to-dos filed into existing projects or areas. "
                "Project and area names are checked before anything is created."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "project": {
                        "type": "object",
                        "description": "A new project to create, with its to-dos",
                        "properties": {
                            "title": {"type": "string"},
                            "notes": {"type": "string"},
                            "area": {"type": "string", "description": "Existing area name"},
                            "when": {"type": "string"},
                            "deadline": {"type": "string"},
                            "tags": {"type": "array", "items": {"type": "string"}},
                            "todos": {"type": "array", "items": TODO_SCHEMA},
                        },
                        "required": ["title"],
                    },
                    "todos": {
                        "type": "array",
                        "description": "To-dos to add to existing lists",
                        "items": {
                            **TODO_SCHEMA,
                            "properties": {
                                **TODO_SCHEMA["properties"],
                                "list": {"type": "string", "description": "Existing project or area name; omit for the Inbox"},
                            },
                        },
                    },
                },
                "additionalProperties": False
            },
        ),
        types.Tool(
            name="create-things3-project",
            description="Create a new project in Things3",
            inputSchema={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "notes": {"type": "string"},
                    "area": {"type": "string"},
                    "when": {"type": "string"},
                    "deadline": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title"]
            },
        ),
        types.Tool(
            name="create-things3-todo",
            description="Create a new to-do in Things3",
            inputSchema={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "notes": {"type": "string"},
                    "when": {"type": "string"},
                    "deadline": {"type": "string"},
                    "checklist": {"type": "array", "items": {"type": "string"}},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "list": {"type": "string"},
                    "heading": {"type": "string"},
                },
                "required": ["title"]
            },
        ),
        types.Tool(
            name="complete-things3-todo",
            description="Mark a Things3 todo as completed by searching for its title",
            inputSchema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "The title or partial title of the todo to complete"},
                },
                "required": ["title"]
            },
        ),
        types.Tool(
            name="search-things3-todos",
            description="Search Things3 to-dos by title or notes, including completed and canceled ones",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search term to look for in todo titles and notes"},
                    "include_completed": {"type": "boolean", "description": "Also search completed and canceled items (default true)"},
                    "completed_limit": {"type": "integer", "minimum": 1, "description": "At most this many completed matches, newest first (default 50)"},
                },
                "required": ["query"]
            },
        )
    ]

@server.call_tool()
async def handle_call_tool(
    name: str, arguments: dict | None
) -> list[types.TextContent | types.ImageContent | types.EmbeddedResource]:
    """
    Handle tool execution requests.
    """
    try:
        if name == "view-inbox":
            # Validate Things3 is accessible
            if not AppleScriptHandler.validate_things3_access():
                return [types.TextContent(type="text", text="Things3 is not available. Please ensure Things3 is installed and running.")]
            
            try:
                todos = AppleScriptHandler.get_inbox_tasks() or []
                if not todos:
                    return [types.TextContent(type="text", text="No todos found in Things3 inbox.")]

                response = ["Todos in Things3 inbox:"]
                for todo in todos:
                    response.append("\n" + format_todo(todo))

                return [types.TextContent(type="text", text="\n".join(response))]
            except Exception as e:
                logger.error(f"Error retrieving inbox tasks: {e}")
                return [types.TextContent(type="text", text=f"Failed to retrieve inbox tasks: {str(e)}")]

        if name == "view-projects":
            # Validate Things3 is accessible
            if not AppleScriptHandler.validate_things3_access():
                return [types.TextContent(type="text", text="Things3 is not available. Please ensure Things3 is installed and running.")]
            
            try:
                projects = AppleScriptHandler.get_projects() or []
                if not projects:
                    return [types.TextContent(type="text", text="No projects found in Things3.")]

                # Group by area in Things' order, with projects outside any area last.
                by_area: dict = {}
                for project in projects:
                    area = project.get("area", "").strip()
                    by_area.setdefault(area, []).append(project.get("title", "").strip() or "Untitled Project")
                if "" in by_area:
                    by_area["No area"] = by_area.pop("")

                response = ["Projects in Things3:"]
                for area, titles in by_area.items():
                    response.append(f"\n{area}:")
                    response.extend(f"• {title}" for title in titles)

                return [types.TextContent(type="text", text="\n".join(response))]
            except Exception as e:
                logger.error(f"Error retrieving projects: {e}")
                return [types.TextContent(type="text", text=f"Failed to retrieve projects: {str(e)}")]

        if name == "view-todos":
            # Validate Things3 is accessible
            if not AppleScriptHandler.validate_things3_access():
                return [types.TextContent(type="text", text="Things3 is not available. Please ensure Things3 is installed and running.")]
            
            try:
                todos = AppleScriptHandler.get_todays_tasks() or []
                if not todos:
                    return [types.TextContent(type="text", text="No todos found in Things3.")]

                response = ["Todos in Things3:"]
                for todo in todos:
                    response.append("\n" + format_todo(todo))

                return [types.TextContent(type="text", text="\n".join(response))]
            except Exception as e:
                logger.error(f"Error retrieving todos: {e}")
                return [types.TextContent(type="text", text=f"Failed to retrieve todos: {str(e)}")]

        if name == "view-list":
            list_name = (arguments or {}).get("list")
            if list_name not in BUILT_IN_LISTS:
                raise ValueError(f"list must be one of: {', '.join(BUILT_IN_LISTS)}")
            days = arguments.get("days", 7) if list_name == "Logbook" else None
            todos = AppleScriptHandler.get_list_todos(list_name, days=days, limit=arguments.get("limit"))
            scope = f" (last {days} days)" if days else ""
            return format_todo_list(
                f"{len(todos)} item(s) in {list_name}{scope}:", todos,
                f"No items in {list_name}{scope}.", show_status=list_name == "Logbook",
            )

        if name == "view-project":
            project = (arguments or {}).get("project", "")
            names = AppleScriptHandler.get_container_names()["projects"]
            if project not in names:
                return [types.TextContent(type="text", text=f"No open project named '{project}'. Open projects: {', '.join(names)}")]
            todos = [{**t, "project": ""} for t in AppleScriptHandler.get_project_todos(project)]
            return format_todo_list(f"{len(todos)} open to-do(s) in {project}:", todos, f"No open to-dos in {project}.")

        if name == "create-things3-bulk":
            project = (arguments or {}).get("project")
            todos = (arguments or {}).get("todos", [])
            if not project and not todos:
                raise ValueError("Provide a project, todos, or both")

            # Things silently files items with an unknown list or area into the Inbox, so check first.
            names = AppleScriptHandler.get_container_names()
            known_lists = set(names["projects"]) | set(names["areas"]) | ({project["title"]} if project else set())
            problems = []
            if project and project.get("area") and project["area"] not in names["areas"]:
                problems.append(f"area '{project['area']}'")
            problems += [f"list '{t['list']}' (for '{t['title']}')" for t in todos if t.get("list") and t["list"] not in known_lists]
            if problems:
                return [types.TextContent(type="text", text=(
                    f"Nothing created. Unknown {'; '.join(problems)}.\n"
                    f"Projects: {', '.join(names['projects'])}\nAreas: {', '.join(names['areas'])}"
                ))]

            items = build_bulk_items(project, todos)
            if count_bulk_items(items) > MAX_BULK_ITEMS:
                raise ValueError(f"Things accepts at most {MAX_BULK_ITEMS} items per call; split the request")

            # The URL scheme gives no reply, so confirm by counting items with each title before and after.
            todo_titles = [t["title"] for t in (project or {}).get("todos", []) + todos]
            before_todos = AppleScriptHandler.count_named(todo_titles)
            before_projects = AppleScriptHandler.count_named([project["title"]], "projects") if project else []

            data = json.dumps(items, ensure_ascii=False)
            XCallbackURLHandler.call_url(f"things:///json?data={quote(data, safe='')}")

            missing = todo_titles
            for _ in range(10):
                await asyncio.sleep(0.5)
                after_todos = AppleScriptHandler.count_named(todo_titles)
                missing = [t for t, b, a in zip(todo_titles, before_todos, after_todos) if a <= b]
                project_ok = not project or AppleScriptHandler.count_named([project["title"]], "projects")[0] > before_projects[0]
                if not missing and project_ok:
                    break

            created = []
            if project:
                created.append(f"project '{project['title']}'" + ("" if project_ok else " (NOT FOUND)"))
            created.append(f"{len(todo_titles) - len(missing)} of {len(todo_titles)} to-do(s)")
            text = f"Created {' and '.join(created)} in Things3."
            if missing:
                text += f"\nNot found after creating: {', '.join(missing)}"
            return [types.TextContent(type="text", text=text)]

        if name == "create-things3-project":
            if not arguments:
                raise ValueError("Missing arguments")

            # Validate Things3 is available
            if not XCallbackURLHandler.validate_things3_available():
                return [
                    types.TextContent(
                        type="text",
                        text="Things3 is not running or not installed. Please start Things3 and try again.",
                    )
                ]

            # Build the Things3 URL with proper encoding
            base_url = "things:///add-project"
            params = {
                "title": arguments["title"]
            }
            
            # Optional parameters
            if "notes" in arguments:
                params["notes"] = arguments["notes"]
            if "area" in arguments:
                params["area"] = arguments["area"]
            if "when" in arguments:
                params["when"] = arguments["when"]
            if "deadline" in arguments:
                params["deadline"] = arguments["deadline"]
            if "tags" in arguments:
                params["tags"] = arguments["tags"]
            
            url = XCallbackURLHandler.build_url(base_url, params)
            logger.info(f"Creating project with URL: {url}")
            
            try:
                XCallbackURLHandler.call_url(url)
                return [
                    types.TextContent(
                        type="text",
                        text=f"Created project '{arguments['title']}' in Things3",
                    )
                ]
            except Exception as e:
                logger.error(f"Error creating project: {e}")
                return [
                    types.TextContent(
                        type="text",
                        text=f"Failed to create project in Things3: {str(e)}",
                    )
                ]

        if name == "create-things3-todo":
            if not arguments:
                raise ValueError("Missing arguments")

            # Validate Things3 is available
            if not XCallbackURLHandler.validate_things3_available():
                return [
                    types.TextContent(
                        type="text",
                        text="Things3 is not running or not installed. Please start Things3 and try again.",
                    )
                ]

            # Build the Things3 URL with proper encoding
            base_url = "things:///add"
            params = {
                "title": arguments["title"]
            }
            
            # Optional parameters
            if "notes" in arguments:
                params["notes"] = arguments["notes"]
            if "when" in arguments:
                params["when"] = arguments["when"]
            if "deadline" in arguments:
                params["deadline"] = arguments["deadline"]
            if "checklist" in arguments:
                params["checklist"] = "\n".join(arguments["checklist"])
            if "tags" in arguments:
                params["tags"] = arguments["tags"]
            if "list" in arguments:
                params["list"] = arguments["list"]
            if "heading" in arguments:
                params["heading"] = arguments["heading"]
            
            url = XCallbackURLHandler.build_url(base_url, params)
            logger.info(f"Creating todo with URL: {url}")
            
            try:
                XCallbackURLHandler.call_url(url)
                return [
                    types.TextContent(
                        type="text",
                        text=f"Created to-do '{arguments['title']}' in Things3",
                    )
                ]
            except Exception as e:
                logger.error(f"Error creating todo: {e}")
                return [
                    types.TextContent(
                        type="text",
                        text=f"Failed to create to-do in Things3: {str(e)}",
                    )
                ]

        if name == "complete-things3-todo":
            if not arguments:
                raise ValueError("Missing arguments")

            # Validate Things3 is available
            if not AppleScriptHandler.validate_things3_access():
                return [
                    types.TextContent(
                        type="text",
                        text="Things3 is not available. Please ensure Things3 is installed and running.",
                    )
                ]

            try:
                success = AppleScriptHandler.complete_todo_by_title(arguments["title"])
                if success:
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Successfully completed todo containing '{arguments['title']}'",
                        )
                    ]
                else:
                    return [
                        types.TextContent(
                            type="text",
                            text=f"No incomplete todo found containing '{arguments['title']}'",
                        )
                    ]
            except Exception as e:
                logger.error(f"Error completing todo: {e}")
                return [
                    types.TextContent(
                        type="text",
                        text=f"Failed to complete todo: {str(e)}",
                    )
                ]

        if name == "search-things3-todos":
            if not arguments:
                raise ValueError("Missing arguments")

            # Validate Things3 is available
            if not AppleScriptHandler.validate_things3_access():
                return [
                    types.TextContent(
                        type="text",
                        text="Things3 is not available. Please ensure Things3 is installed and running.",
                    )
                ]

            try:
                todos = AppleScriptHandler.search_todos(
                    arguments["query"],
                    include_completed=arguments.get("include_completed", True),
                    completed_limit=arguments.get("completed_limit", 50),
                )
                return format_todo_list(
                    f"Found {len(todos)} todo(s) matching '{arguments['query']}':", todos,
                    f"No todos found matching '{arguments['query']}'", show_status=True,
                )
            except Exception as e:
                logger.error(f"Error searching todos: {e}")
                return [
                    types.TextContent(
                        type="text",
                        text=f"Failed to search todos: {str(e)}",
                    )
                ]

        raise ValueError(f"Unknown tool: {name}")

    except Exception as e:
        logger.error(f"Error handling tool {name}: {e}")
        return [types.TextContent(type="text", text=f"Error: {str(e)}")]

async def main():
    """Run the server."""
    logger.info("Starting Things3 MCP server...")
    
    # Handle graceful shutdown
    def handle_signal(signum, frame):
        logger.info("Shutting down gracefully...")
        raise SystemExit(0)

    import signal
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    # Run the server using stdin/stdout streams
    try:
        async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                InitializationOptions(
                    server_name="mcp-server-things3",
                    server_version="0.1.0",
                    capabilities=server.get_capabilities(
                        notification_options=NotificationOptions(),
                        experimental_capabilities={},
                    ),
                ),
            )
    except SystemExit:
        pass
    except Exception as e:
        logger.error(f"Server error: {e}")
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    asyncio.run(main())