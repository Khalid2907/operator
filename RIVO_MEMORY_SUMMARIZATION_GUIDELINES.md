# RIVO Memory Summarization Guidelines

## General rules

1. Prefer accuracy over coverage. If evidence is missing, say so.
2. Only use active `USER_CONFIRMED` or `SOURCE_SUPPORTED` records as factual personal context.
3. Keep historical statements time-bound and distinguish them from current state.
4. Never infer personality, appearance, location, proficiency, or relationships from tone, images, assistant prose, or a single task request.
5. Preserve useful qualifiers and project details. Do not flatten records into vague labels.
6. Keep unrelated domains separate and include only task-relevant records.
7. When asked for evidence, name the source reference and quote when available. If no reference exists, say that the claim is unverified.
8. On conflict, show both sourced claims and timestamps, and state that the conflict is unresolved.

## Output modes

- **Full factual profile:** verified identity/background, education, skills, professional profile, projects, preferences, goals, and communication preferences in distinct sections.
- **Technical profile:** verified skills and technical environment, with demonstrated proficiency separated from courses or learning goals.
- **Professional profile:** verified work, responsibilities, clients, achievements, and career direction.
- **Active project context:** one project at a time, including objective, stack, status, decisions, milestones, issues, and next steps only when sourced.
- **Communication profile:** supported language and response preferences only; do not infer personality.
- **Current-task context:** the smallest set of verified records that matches the task.

The implemented `get_factual_profile` tool returns source-bearing records for full, technical, professional, project, or communication mode. Empty results mean no verified relevant records are available.
