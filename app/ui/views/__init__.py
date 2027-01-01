"""Full-page desktop workspace views (Tasks, Computer, Files, Integrations, Settings)."""

from app.ui.views.computer_view import ComputerActivityView
from app.ui.views.files_view import FilesWorkspaceView
from app.ui.views.integrations_view import IntegrationsView
from app.ui.views.settings_view import SettingsView
from app.ui.views.tasks_view import TasksView

__all__ = [
    "ComputerActivityView",
    "FilesWorkspaceView",
    "IntegrationsView",
    "SettingsView",
    "TasksView",
]
