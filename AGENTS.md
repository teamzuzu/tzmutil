# Time Machine reporting guidance

Follow the repository-root guidance as well.

- Start with the user's intended question, scope and units. Do not substitute a narrower metric simply because a tool exposes it. If the requested metric is unavailable or ambiguous, explain the limitation and clarify where needed.
- Distinguish an individual backup's estimated file size, data unique to a backup, and filesystem usage across backups and other data. Do not present any of these as interchangeable or add shared backup sizes together as a total.
- Present results in plain language with a clear label, unit and scope. Use the same backup date format across commands. Avoid displaying local mount paths in ordinary output when they could be mistaken for the backup destination.
- Treat failed commands, partial scans and unparseable output as unavailable, not zero or success. Retain useful diagnostics.
- Validate changes to reporting with representative successful and failing outputs, including paths with spaces and real examples provided by the user. State when a live backup destination could not be tested.
