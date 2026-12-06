import subprocess
from typing import List, Dict, Any, Optional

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

    # ASCII unit/record separators: never present in normal task text, unlike commas or braces.
    FIELD_SEP = "\x1f"
    RECORD_SEP = "\x1e"

    # AppleScript snippet that sets todoFields to the standard fields of todo `t`.
    TODO_FIELDS_SCRIPT = """
                set taskNotes to ""
                if notes of t is not missing value then set taskNotes to notes of t
                set dueDate to ""
                if due date of t is not missing value then set dueDate to ((due date of t) as string)
                set whenDate to ""
                if activation date of t is not missing value then set whenDate to ((activation date of t) as string)
                set taskStatus to "incomplete"
                if status of t is completed then set taskStatus to "completed"
                if status of t is canceled then set taskStatus to "canceled"
                set tagText to ""
                try
                    set tagText to tag names of t
                end try
                set projectName to ""
                set areaName to ""
                try
                    if project of t is not missing value then
                        set projectName to name of project of t
                        -- A to-do in a project inherits the project's area.
                        if area of project of t is not missing value then set areaName to name of area of project of t
                    end if
                end try
                try
                    if area of t is not missing value then set areaName to name of area of t
                end try
                set todoFields to {name of t, taskNotes, dueDate, whenDate, tagText, taskStatus, projectName, areaName}
    """
    TODO_KEYS = ["title", "notes", "due_date", "when", "tags", "status", "project", "area"]

    @staticmethod
    def _run_records(body: str, keys: List[str]) -> List[Dict[str, Any]]:
        """
        Run an AppleScript `body` (inside a Things3 tell block) that appends field lists
        to `resultList`, and parse the delimited output into dicts keyed by `keys`.
        """
        script = f'''
        set FS to (ASCII character 31)
        set RS to (ASCII character 30)
        set resultList to {{}}
        tell application "Things3"
            {body}
        end tell
        set rows to {{}}
        repeat with rec in resultList
            set AppleScript's text item delimiters to FS
            set end of rows to (rec as string)
        end repeat
        set AppleScript's text item delimiters to RS
        set output to rows as string
        set AppleScript's text item delimiters to ""
        return output
        '''
        result = subprocess.run(
            ['osascript', '-e', script], capture_output=True, text=True
        )
        if result.returncode != 0:
            raise RuntimeError(f"Failed to execute AppleScript: {result.stderr.strip()}")
        # Strip only osascript's trailing newline so empty trailing fields survive.
        output = result.stdout.rstrip("\n")
        if not output:
            return []
        return [
            dict(zip(keys, row.split(AppleScriptHandler.FIELD_SEP)))
            for row in output.split(AppleScriptHandler.RECORD_SEP)
        ]

    @staticmethod
    def _get_list_todos(list_name: str) -> List[Dict[str, Any]]:
        body = f'''
            repeat with t in to dos of list "{list_name}"
                {AppleScriptHandler.TODO_FIELDS_SCRIPT}
                set end of resultList to todoFields
            end repeat
        '''
        return AppleScriptHandler._run_records(body, AppleScriptHandler.TODO_KEYS)

    @staticmethod
    def get_inbox_tasks() -> List[Dict[str, Any]]:
        """Retrieves tasks from the Inbox."""
        return AppleScriptHandler._get_list_todos("Inbox")

    @staticmethod
    def get_todays_tasks() -> List[Dict[str, Any]]:
        """Retrieves tasks from the Today list."""
        return AppleScriptHandler._get_list_todos("Today")

    @staticmethod
    def get_projects() -> List[Dict[str, str]]:
        """Retrieves all projects from Things3."""
        body = '''
            repeat with p in projects
                set projectNotes to ""
                if notes of p is not missing value then set projectNotes to notes of p
                set areaName to ""
                try
                    if area of p is not missing value then set areaName to name of area of p
                end try
                set end of resultList to {name of p, projectNotes, areaName}
            end repeat
        '''
        return AppleScriptHandler._run_records(body, ["title", "notes", "area"])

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
    def search_todos(query: str) -> List[Dict[str, Any]]:
        """Search for todos by title or notes."""
        body = f'''
            set searchQuery to "{AppleScriptHandler.safe_string_for_applescript(query)}"
            repeat with t in (to dos whose name contains searchQuery or notes contains searchQuery)
                {AppleScriptHandler.TODO_FIELDS_SCRIPT}
                set end of resultList to todoFields
            end repeat
        '''
        return AppleScriptHandler._run_records(body, AppleScriptHandler.TODO_KEYS)
