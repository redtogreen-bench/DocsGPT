from datetime import datetime
from typing import Any, Dict, List, Optional
import uuid

from .base import Tool
from application.core.mongo_db import MongoDB
from application.core.settings import settings


class TodoListTool(Tool):
    """Todo List

    Manages todo items for users. Supports creating, viewing, updating, and deleting todos.
    """

    # Fields a todo document may expose to callers.
    _UPDATABLE_FIELDS = ("title", "description", "status")

    def __init__(self, tool_config: Optional[Dict[str, Any]] = None, user_id: Optional[str] = None) -> None:
        """Initialize the tool.

        Args:
            tool_config: Optional tool configuration. Should include:
                - tool_id: Unique identifier for this todo list tool instance (from user_tools._id)
                           This ensures each user's tool configuration has isolated todos
            user_id: The authenticated user's id (should come from decoded_token["sub"]).
        """
        self.user_id: Optional[str] = user_id

        # Get tool_id from configuration (passed from user_tools._id in production)
        # In production, tool_id is the MongoDB ObjectId string from user_tools collection
        if tool_config and "tool_id" in tool_config:
            self.tool_id = tool_config["tool_id"]
        elif user_id:
            # Fallback for backward compatibility or testing
            self.tool_id = f"default_{user_id}"
        else:
            # Last resort fallback (shouldn't happen in normal use)
            self.tool_id = str(uuid.uuid4())

        db = MongoDB.get_client()[settings.MONGO_DB_NAME]
        self.collection = db["todos"]

    # -----------------------------
    # Action implementations
    # -----------------------------
    def execute_action(self, action_name: str, **kwargs: Any) -> Dict[str, Any]:
        """Execute an action by name.

        Args:
            action_name: One of todo_list, todo_create, todo_get, todo_update,
                todo_complete, todo_delete.
            **kwargs: Parameters for the action.

        Returns:
            A dictionary describing the outcome, including a ``status_code``.
        """
        if not self.user_id:
            return {
                "status_code": 401,
                "message": "TodoListTool requires a valid user_id.",
            }

        actions = {
            "todo_list": self._list,
            "todo_create": self._create,
            "todo_get": self._get,
            "todo_update": self._update,
            "todo_complete": self._complete,
            "todo_delete": self._delete,
            # Legacy unprefixed names, still stored in user_tools.actions for
            # tools created before the actions were renamed.
            "list": self._list,
            "create": self._create,
            "get": self._get,
            "update": self._update,
            "complete": self._complete,
            "delete": self._delete,
        }

        handler = actions.get(action_name)
        if handler is None:
            return {
                "status_code": 400,
                "message": f"Unknown action: {action_name}",
            }

        return handler(**kwargs)

    def get_actions_metadata(self) -> List[Dict[str, Any]]:
        """Return JSON metadata describing supported actions for tool schemas."""
        return [
            {
                "name": "todo_list",
                "description": "List all todos for the user.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "todo_create",
                "description": "Create a new todo item.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {
                            "type": "string",
                            "description": "Title of the todo item."
                        },
                        "description": {
                            "type": "string",
                            "description": "Optional longer description of the todo item."
                        },
                    },
                    "required": ["title"],
                },
            },
            {
                "name": "todo_get",
                "description": "Get a specific todo by ID.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "todo_id": {
                            "type": "integer",
                            "description": "The ID of the todo to retrieve."
                        }
                    },
                    "required": ["todo_id"],
                },
            },
            {
                "name": "todo_update",
                "description": "Update a todo's title, description or status by ID.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "todo_id": {
                            "type": "integer",
                            "description": "The ID of the todo to update."
                        },
                        "updates": {
                            "type": "object",
                            "description": "Fields to update: title, description and/or status."
                        },
                    },
                    "required": ["todo_id", "updates"],
                },
            },
            {
                "name": "todo_complete",
                "description": "Mark a todo as completed.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "todo_id": {
                            "type": "integer",
                            "description": "The ID of the todo to mark as completed."
                        }
                    },
                    "required": ["todo_id"],
                },
            },
            {
                "name": "todo_delete",
                "description": "Delete a specific todo by ID.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "todo_id": {
                            "type": "integer",
                            "description": "The ID of the todo to delete."
                        }
                    },
                    "required": ["todo_id"],
                },
            },
        ]

    def get_config_requirements(self) -> Dict[str, Any]:
        """Return configuration requirements."""
        return {}

    # -----------------------------
    # Internal helpers
    # -----------------------------
    def _coerce_todo_id(self, value: Optional[Any]) -> Optional[int]:
        """Convert todo identifiers to sequential integers."""
        if value is None:
            return None

        if isinstance(value, int):
            return value if value > 0 else None

        if isinstance(value, str):
            stripped = value.strip()
            if stripped.isdigit():
                numeric_value = int(stripped)
                return numeric_value if numeric_value > 0 else None

        return None

    def _serialize(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        """Return a JSON-friendly copy of a todo document."""
        todo = {
            "todo_id": doc.get("todo_id"),
            "title": doc.get("title", "Untitled"),
            "description": doc.get("description", ""),
            "status": doc.get("status", "open"),
        }
        for field in ("created_at", "updated_at"):
            value = doc.get(field)
            todo[field] = value.isoformat() if isinstance(value, datetime) else value
        return todo

    def _get_next_todo_id(self) -> int:
        """Get the next sequential todo_id for this user and tool.

        Returns a simple integer (1, 2, 3, ...) scoped to this user/tool.
        With 5-10 todos max, scanning is negligible.
        """
        todos = list(self.collection.find(
            {"user_id": self.user_id, "tool_id": self.tool_id}
        ))

        # Find the maximum todo_id
        max_id = 0
        for todo in todos:
            todo_id = self._coerce_todo_id(todo.get("todo_id"))
            if todo_id is not None:
                max_id = max(max_id, todo_id)

        return max_id + 1

    def _list(self) -> Dict[str, Any]:
        """List all todos for the user."""
        cursor = self.collection.find({"user_id": self.user_id, "tool_id": self.tool_id})
        todos = list(cursor)

        if not todos:
            return {
                "status_code": 200,
                "todos": [],
                "message": "No todos found.",
            }

        todos.sort(key=lambda doc: self._coerce_todo_id(doc.get("todo_id")) or 0)

        return {
            "status_code": 200,
            "todos": [self._serialize(doc) for doc in todos],
            "message": f"Found {len(todos)} todo(s).",
        }

    def _create(self, title: Optional[str] = None, description: Optional[str] = None) -> Dict[str, Any]:
        """Create a new todo item."""
        title = (title or "").strip()
        if not title:
            return {
                "status_code": 400,
                "message": "Title is required.",
            }

        now = datetime.now()
        todo_id = self._get_next_todo_id()

        doc = {
            "todo_id": todo_id,
            "user_id": self.user_id,
            "tool_id": self.tool_id,
            "title": title,
            "description": (description or "").strip(),
            "status": "open",
            "created_at": now,
            "updated_at": now,
        }
        self.collection.insert_one(doc)

        return {
            "status_code": 201,
            "todo_id": todo_id,
            "todo": self._serialize(doc),
            "message": f"Todo created with ID {todo_id}: {title}",
        }

    def _get(self, todo_id: Optional[Any] = None) -> Dict[str, Any]:
        """Get a specific todo by ID."""
        parsed_todo_id = self._coerce_todo_id(todo_id)
        if parsed_todo_id is None:
            return {
                "status_code": 400,
                "message": "todo_id must be a positive integer.",
            }

        doc = self.collection.find_one({
            "user_id": self.user_id,
            "tool_id": self.tool_id,
            "todo_id": parsed_todo_id
        })

        if not doc:
            return {
                "status_code": 404,
                "message": f"Todo with ID {parsed_todo_id} not found.",
            }

        return {
            "status_code": 200,
            "todo": self._serialize(doc),
        }

    def _update(
        self,
        todo_id: Optional[Any] = None,
        updates: Optional[Dict[str, Any]] = None,
        title: Optional[str] = None,
        description: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Update a todo's fields by ID."""
        parsed_todo_id = self._coerce_todo_id(todo_id)
        if parsed_todo_id is None:
            return {
                "status_code": 400,
                "message": "todo_id must be a positive integer.",
            }

        fields: Dict[str, Any] = {}
        if isinstance(updates, dict):
            fields.update(updates)
        for field, value in (("title", title), ("description", description), ("status", status)):
            if value is not None:
                fields[field] = value

        unknown = [key for key in fields if key not in self._UPDATABLE_FIELDS]
        if unknown:
            return {
                "status_code": 400,
                "message": f"Cannot update field(s): {', '.join(sorted(unknown))}.",
            }

        if not fields:
            return {
                "status_code": 400,
                "message": "No updates provided.",
            }

        if "title" in fields:
            fields["title"] = (fields["title"] or "").strip()
            if not fields["title"]:
                return {
                    "status_code": 400,
                    "message": "Title is required.",
                }

        fields["updated_at"] = datetime.now()

        result = self.collection.update_one(
            {"user_id": self.user_id, "tool_id": self.tool_id, "todo_id": parsed_todo_id},
            {"$set": fields}
        )

        if result.matched_count == 0:
            return {
                "status_code": 404,
                "message": f"Todo with ID {parsed_todo_id} not found.",
            }

        return {
            "status_code": 200,
            "todo_id": parsed_todo_id,
            "updated_fields": sorted(key for key in fields if key != "updated_at"),
            "message": f"Todo {parsed_todo_id} updated.",
        }

    def _complete(self, todo_id: Optional[Any] = None) -> Dict[str, Any]:
        """Mark a todo as completed."""
        parsed_todo_id = self._coerce_todo_id(todo_id)
        if parsed_todo_id is None:
            return {
                "status_code": 400,
                "message": "todo_id must be a positive integer.",
            }

        result = self.collection.update_one(
            {"user_id": self.user_id, "tool_id": self.tool_id, "todo_id": parsed_todo_id},
            {"$set": {"status": "completed", "updated_at": datetime.now()}}
        )

        if result.matched_count == 0:
            return {
                "status_code": 404,
                "message": f"Todo with ID {parsed_todo_id} not found.",
            }

        return {
            "status_code": 200,
            "todo_id": parsed_todo_id,
            "message": f"Todo {parsed_todo_id} marked as completed.",
        }

    def _delete(self, todo_id: Optional[Any] = None) -> Dict[str, Any]:
        """Delete a specific todo by ID."""
        parsed_todo_id = self._coerce_todo_id(todo_id)
        if parsed_todo_id is None:
            return {
                "status_code": 400,
                "message": "todo_id must be a positive integer.",
            }

        result = self.collection.delete_one({
            "user_id": self.user_id,
            "tool_id": self.tool_id,
            "todo_id": parsed_todo_id
        })

        if result.deleted_count == 0:
            return {
                "status_code": 404,
                "message": f"Todo with ID {parsed_todo_id} not found.",
            }

        return {
            "status_code": 200,
            "todo_id": parsed_todo_id,
            "message": f"Todo {parsed_todo_id} deleted.",
        }
