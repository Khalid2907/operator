---
name: workspace-organizer
description: Safely inspect, categorize, move, and verify files inside the authorized Rivo workspace.
---

# Workspace Organizer Playbook

1. **Survey first**: Call `list_directory(path=".")` or `search_files` to inspect exact filenames and extensions before moving anything.
2. **Group cleanly**:
   - Documents: `.pdf`, `.docx`, `.md`, `.txt`, `.rtf`
   - Images: `.png`, `.jpg`, `.jpeg`, `.webp`, `.svg`
   - Data / Code: `.csv`, `.json`, `.py`, `.js`, `.ts`, `.html`, `.css`
3. **Create folders & move**:
   - Call `create_directory` for each target folder, then `move_file(source=..., destination=...)`.
   - Never delete files unless the user explicitly asked to delete them (deletion always asks approval).
4. **Verify**: Call `list_directory` on the organized folders and return a concise summary table of what moved.
