import json
import subprocess
from datetime import datetime
from typing import List, Dict, Any, Optional

def _local_iso(utc_iso: str) -> str:
    """Convert Things' JSON UTC timestamp ('2026-12-05T07:00:00Z') to local time."""
    moment = datetime.fromisoformat(utc_iso.replace("Z", "+00:00"))
    return moment.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")


class AppleScriptHandler:
    """Handles AppleScript execution for Things3 data retrieval."""

    @staticmethod
    def run_script(script: str) -> str:
        """
        Executes an AppleScript and returns its output.
        """
        try:
            result = subprocess.run(
                ['osascript', '-e', script],
                check=True,
                capture_output=True,
                text=True
            )
            return result.stdout.strip()
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Failed to execute AppleScript: {e}")

    @staticmethod
    def safe_string_for_applescript(text: str) -> str:
        """
        Safely escape a string for use in AppleScript by handling quotes and special characters.
        """
        if not text:
            return ""
        
        # Replace backslashes first to avoid double escaping
        text = text.replace("\\", "\\\\")
        # Replace quotes with escaped quotes
        text = text.replace('"', '\\"')
        # Replace newlines with \\n
        text = text.replace("\n", "\\n")
        text = text.replace("\r", "\\r")
        
        return text

    # ASCII separators: never present in normal task text, unlike commas or braces.
    FIELD_SEP = "\x1f"
    RECORD_SEP = "\x1e"
    GROUP_SEP = "\x1d"

    # Optional dates by output key. A batched read of an optional property skips
    # missing values, so each date is read only from the to-dos that have one.
    DATE_FIELDS = {"due_date": "due date", "when": "activation date", "completed": "completion date"}

    SCRIPT_PRELUDE = """
        on joinList(theList, delim)
            set AppleScript's text item delimiters to delim
            set joined to theList as string
            set AppleScript's text item delimiters to ""
            return joined
        end joinList

        on isoDates(theDates)
            set out to {}
            repeat with d in theDates
                set end of out to ((contents of d) as «class isot» as string)
            end repeat
            return out
        end isoDates

        set FS to (ASCII character 31)
        set RS to (ASCII character 30)
        set GS to (ASCII character 29)
        -- Things rejects "is not missing value" in whose clauses; "> earliest" means "is set".
        set earliest to current date
        set year of earliest to 1900
    """

    # Inside a Things3 tell block: appends one section of project rows (id, name,
    # comma-joined open to-do ids) and one of area rows (name, comma-joined item ids,
    # which include the area's projects) to `sections`.
    CONTAINER_MAPS_SCRIPT = """
            set pRows to {}
            repeat with p in projects
                set end of pRows to my joinList({id of p, name of p, my joinList(id of to dos of p, ",")}, FS)
            end repeat
            set end of sections to my joinList(pRows, RS)
            set aRows to {}
            repeat with a in areas
                set end of aRows to my joinList({name of a, my joinList(id of to dos of a, ",")}, FS)
            end repeat
            set end of sections to my joinList(aRows, RS)
    """

    @staticmethod
    def _osascript(script: str) -> str:
        result = subprocess.run(['osascript', '-e', script], capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"Failed to execute AppleScript: {result.stderr.strip()}")
        # Strip only osascript's trailing newline so empty trailing fields survive.
        return result.stdout.rstrip("\n")

    @staticmethod
    def _rows(section: str) -> List[List[str]]:
        return [row.split(AppleScriptHandler.FIELD_SEP) for row in section.split(AppleScriptHandler.RECORD_SEP) if row]

    @staticmethod
    def _parse_container_maps(project_section: str, area_section: str):
        """Return ({project id: name}, {item id: project id}, {item id: area name})."""
        project_names, project_of, area_of = {}, {}, {}
        for pid, name, todo_ids in AppleScriptHandler._rows(project_section):
            project_names[pid] = name
            for tid in filter(None, todo_ids.split(",")):
                project_of[tid] = pid
        for name, item_ids in AppleScriptHandler._rows(area_section):
            for iid in filter(None, item_ids.split(",")):
                area_of[iid] = name
        return project_names, project_of, area_of

    @staticmethod
    def _target(base: str, *conditions: str) -> str:
        """AppleScript for collection `base` filtered by the non-empty `conditions`."""
        joined = " and ".join(f"({c})" for c in conditions if c)
        return f"({base} whose {joined})" if joined else f"({base})"

    @staticmethod
    def _read_todos(base: str, where: str = "", limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Read the to-dos in AppleScript collection `base` (e.g. 'to dos of list "Today"'),
        optionally filtered by a `whose` clause, in Things' order.

        Fetches every to-do's properties in one call and uses the JSON copy Things
        includes in them, which has the project's name built in. Each call to Things
        is slow on big lists like the Logbook, so this is much faster than reading
        property by property. That JSON key is undocumented, so if a Things update
        drops it this falls back to _read_todos_batched.
        """
        script = AppleScriptHandler.SCRIPT_PRELUDE + f"""
        set sections to {{}}
        tell application "Things3"
            set P to properties of {AppleScriptHandler._target(base, where)}
            set rows to {{}}
            repeat with r in P
                set rec to contents of r
                try
                    set todoJson to _private_experimental_ json of rec
                on error
                    return "NO_JSON"
                end try
                set itemKind to "to-do"
                if class of rec is project then set itemKind to "project"
                -- The JSON's status says "open" for canceled projects, so use the record's.
                set statusText to "open"
                if status of rec is completed then set statusText to "completed"
                if status of rec is canceled then set statusText to "canceled"
                set end of rows to my joinList({{itemKind, statusText, todoJson}}, FS)
            end repeat
            set end of sections to my joinList(rows, RS)
            {AppleScriptHandler.CONTAINER_MAPS_SCRIPT}
        end tell
        return my joinList(sections, GS)
        """
        output = AppleScriptHandler._osascript(script)
        if output == "NO_JSON":
            return AppleScriptHandler._read_todos_batched(base, where, limit)

        todo_section, project_section, area_section = output.split(AppleScriptHandler.GROUP_SEP)
        project_names, project_of, area_of = AppleScriptHandler._parse_container_maps(project_section, area_section)
        rows = AppleScriptHandler._rows(todo_section)
        if limit is not None:
            rows = rows[:limit]

        todos = []
        for kind, status, raw in rows:
            data = json.loads(raw)
            # The JSON omits the project of a to-do under a heading; the project map has open ones.
            project = data.get("project") or {}
            pid = project.get("id") or project_of.get(data.get("id", ""), "")
            todo = {
                "id": data.get("id", ""),
                "title": data.get("name", ""),
                "notes": data.get("notes", ""),
                "tags": data.get("tagNames", ""),
                "status": status,
                "kind": kind,
                "project": project.get("name") or project_names.get(pid, ""),
                # A to-do in a project inherits the project's area.
                "area": (data.get("area") or {}).get("name") or area_of.get(pid, ""),
            }
            for key, json_key in [("due_date", "deadline"), ("when", "when"), ("completed", "completionDate")]:
                if data.get(json_key):
                    todo[key] = _local_iso(data[json_key])
            todos.append(todo)
        AppleScriptHandler._place_unplaced_finished(todos, area_of)
        return todos

    @staticmethod
    def _read_todos_batched(base: str, where: str = "", limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Fallback for _read_todos: one batched call per property. Slower, especially
        on the Logbook, but uses only Things' documented scripting properties.
        """
        date_sections = "".join(f"""
            set D to a reference to {AppleScriptHandler._target(base, where, f"{prop} > earliest")}
            set end of sections to my joinList({{my joinList(id of D, FS), my joinList(my isoDates({prop} of D), FS)}}, RS)
        """ for prop in AppleScriptHandler.DATE_FIELDS.values())

        script = AppleScriptHandler.SCRIPT_PRELUDE + f"""
        set sections to {{}}
        tell application "Things3"
            set R to a reference to {AppleScriptHandler._target(base, where)}
            set ids to id of R
            set nms to name of R
            set nts to notes of R
            set tgs to tag names of R
            set statusValues to status of R
            set sts to {{}}
            repeat with taskStatus in statusValues
                if contents of taskStatus is completed then
                    set end of sts to "completed"
                else if contents of taskStatus is canceled then
                    set end of sts to "canceled"
                else
                    set end of sts to "open"
                end if
            end repeat
            set rows to {{}}
            repeat with i from 1 to count of ids
                set end of rows to my joinList({{item i of ids, item i of nms, item i of nts, item i of tgs, item i of sts}}, FS)
            end repeat
            set end of sections to my joinList(rows, RS)
            {date_sections}
            {AppleScriptHandler.CONTAINER_MAPS_SCRIPT}
        end tell
        return my joinList(sections, GS)
        """
        sections = AppleScriptHandler._osascript(script).split(AppleScriptHandler.GROUP_SEP)

        todos = [
            dict(zip(["id", "title", "notes", "tags", "status"], row))
            for row in AppleScriptHandler._rows(sections[0])
        ]
        by_id = {t["id"]: t for t in todos}
        for key, section in zip(AppleScriptHandler.DATE_FIELDS, sections[1:4]):
            ids_part, _, dates_part = section.partition(AppleScriptHandler.RECORD_SEP)
            for tid, iso in zip(ids_part.split(AppleScriptHandler.FIELD_SEP), dates_part.split(AppleScriptHandler.FIELD_SEP)):
                if tid in by_id:
                    by_id[tid][key] = iso

        if limit is not None:
            todos = todos[:limit]

        project_names, project_of, area_of = AppleScriptHandler._parse_container_maps(sections[4], sections[5])
        for t in todos:
            pid = project_of.get(t["id"], "")
            t["project"] = project_names.get(pid, "")
            # A to-do in a project inherits the project's area.
            t["area"] = area_of.get(t["id"]) or area_of.get(pid, "")

        AppleScriptHandler._place_unplaced_finished(todos, area_of)
        return todos

    @staticmethod
    def _place_unplaced_finished(todos: List[Dict[str, Any]], area_of: Dict[str, str]) -> None:
        """Projects list only their open to-dos, so finished ones with no home found need a direct lookup."""
        unplaced = [t for t in todos if t["status"] != "open" and not t["project"] and not t["area"]]
        if unplaced:
            AppleScriptHandler._place_finished_todos(unplaced, area_of)

    @staticmethod
    def _place_finished_todos(todos: List[Dict[str, Any]], area_of: Dict[str, str]) -> None:
        """Fill in project and area for completed or canceled to-dos, one lookup each."""
        id_list = ", ".join(f'"{t["id"]}"' for t in todos)
        script = AppleScriptHandler.SCRIPT_PRELUDE + f"""
        set rows to {{}}
        tell application "Things3"
            repeat with tid in {{{id_list}}}
                set t to to do id tid
                set pid to ""
                set pName to ""
                set aName to ""
                try
                    set p to project of t
                    if p is not missing value then
                        set pid to id of p
                        set pName to name of p
                    end if
                end try
                try
                    set a to area of t
                    if a is not missing value then set aName to name of a
                end try
                set end of rows to my joinList({{pid, pName, aName}}, FS)
            end repeat
        end tell
        return my joinList(rows, RS)
        """
        rows = AppleScriptHandler._rows(AppleScriptHandler._osascript(script))
        for t, (pid, project_name, area_name) in zip(todos, rows):
            t["project"] = project_name
            t["area"] = area_name or area_of.get(pid, "")

    @staticmethod
    def get_list_todos(list_name: str, days: Optional[int] = None, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Read a built-in list (Inbox, Today, Upcoming, Anytime, Someday, Logbook).
        `days` keeps only to-dos completed in the last N days (Logbook).
        """
        where = f"completion date ≥ ((current date) - {int(days)} * days)" if days else ""
        return AppleScriptHandler._read_todos(f'to dos of list "{list_name}"', where, limit)

    @staticmethod
    def get_project_todos(project_name: str) -> List[Dict[str, Any]]:
        """Read the open to-dos in a project."""
        name = AppleScriptHandler.safe_string_for_applescript(project_name)
        return AppleScriptHandler._read_todos(f'to dos of project "{name}"')

    @staticmethod
    def get_inbox_tasks() -> List[Dict[str, Any]]:
        """Retrieves tasks from the Inbox."""
        return AppleScriptHandler.get_list_todos("Inbox")

    @staticmethod
    def get_todays_tasks() -> List[Dict[str, Any]]:
        """Retrieves tasks from the Today list."""
        return AppleScriptHandler.get_list_todos("Today")

    @staticmethod
    def get_projects() -> List[Dict[str, str]]:
        """Retrieves all open projects with their areas, in Things' order."""
        script = AppleScriptHandler.SCRIPT_PRELUDE + f"""
        set sections to {{}}
        tell application "Things3"
            {AppleScriptHandler.CONTAINER_MAPS_SCRIPT}
        end tell
        return my joinList(sections, GS)
        """
        project_section, area_section = AppleScriptHandler._osascript(script).split(AppleScriptHandler.GROUP_SEP)
        project_names, _, area_of = AppleScriptHandler._parse_container_maps(project_section, area_section)
        return [{"title": name, "area": area_of.get(pid, "")} for pid, name in project_names.items()]

    @staticmethod
    def get_container_names() -> Dict[str, List[str]]:
        """Names of open projects and of areas, for checking where new items will go."""
        script = AppleScriptHandler.SCRIPT_PRELUDE + """
        tell application "Things3"
            return my joinList({my joinList(name of projects, FS), my joinList(name of areas, FS)}, GS)
        end tell
        """
        projects, _, areas = AppleScriptHandler._osascript(script).partition(AppleScriptHandler.GROUP_SEP)
        return {
            "projects": [n for n in projects.split(AppleScriptHandler.FIELD_SEP) if n],
            "areas": [n for n in areas.split(AppleScriptHandler.FIELD_SEP) if n],
        }

    @staticmethod
    def count_named(titles: List[str], collection: str = "to dos") -> List[int]:
        """How many items of `collection` ("to dos" or "projects") have each exact title."""
        if not titles:
            return []
        quoted = ", ".join(f'"{AppleScriptHandler.safe_string_for_applescript(t)}"' for t in titles)
        script = AppleScriptHandler.SCRIPT_PRELUDE + f"""
        set counts to {{}}
        tell application "Things3"
            repeat with t in {{{quoted}}}
                set end of counts to (count of ({collection} whose name is (contents of t)))
            end repeat
        end tell
        return my joinList(counts, FS)
        """
        return [int(n) for n in AppleScriptHandler._osascript(script).split(AppleScriptHandler.FIELD_SEP)]

    @staticmethod
    def validate_things3_access() -> bool:
        """
        Validate that Things3 is accessible and responsive.
        """
        try:
            script = '''
            tell application "Things3"
                return name of application "Things3"
            end tell
            '''
            result = AppleScriptHandler.run_script(script)
            return "Things3" in result
        except Exception:
            return False

    @staticmethod
    def complete_todo_by_title(title_search: str) -> bool:
        """
        Mark a todo as completed by searching for its title.
        """
        script = f'''
        tell application "Things3"
            set foundTodo to missing value
            
            -- Search in Today list
            set todayTodos to to dos of list "Today"
            repeat with t in todayTodos
                if name of t contains "{AppleScriptHandler.safe_string_for_applescript(title_search)}" then
                    set foundTodo to t
                    exit repeat
                end if
            end repeat
            
            -- If not found in Today, search in Inbox
            if foundTodo is missing value then
                set inboxTodos to to dos of list "Inbox"
                repeat with t in inboxTodos
                    if name of t contains "{AppleScriptHandler.safe_string_for_applescript(title_search)}" then
                        set foundTodo to t
                        exit repeat
                    end if
                end repeat
            end if
            
            -- If not found in standard lists, search all todos
            if foundTodo is missing value then
                set allTodos to to dos
                repeat with t in allTodos
                    if name of t contains "{AppleScriptHandler.safe_string_for_applescript(title_search)}" and status of t is not completed then
                        set foundTodo to t
                        exit repeat
                    end if
                end repeat
            end if
            
            -- Complete the todo if found
            if foundTodo is not missing value then
                set status of foundTodo to completed
                return "COMPLETED:" & name of foundTodo
            else
                return "NOT_FOUND"
            end if
        end tell
        '''
        
        try:
            result = AppleScriptHandler.run_script(script)
            return result.startswith("COMPLETED:")
        except Exception:
            return False

    @staticmethod
    def search_todos(query: str, include_completed: bool = True, completed_limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Search to-do titles and notes. Things' top-level to-do collection holds only open
        items, so completed and canceled ones come from the Logbook, newest first.
        """
        q = AppleScriptHandler.safe_string_for_applescript(query)
        where = f'name contains "{q}" or notes contains "{q}"'
        todos = AppleScriptHandler._read_todos("to dos", where)
        if include_completed:
            todos += AppleScriptHandler._read_todos('to dos of list "Logbook"', where, completed_limit)
        return todos
