---
section: Fixed
---
- **The dashboard reports an unacceptable evidence archive as failed, records metadata rebuilds, and signs out more completely.** When the server answers a verify request with the verdict "not valid", the evidence page and list now show the check as failed instead of "Not verified". "Rebuild metadata DB" writes a `rebuild_metadata_db` audit record for every confirmed attempt, its dialog says that the live database is not replaced, and the tab shows the path of the file written. Signing out also revokes the viewer tokens of a session that had already reached its time limit or been pushed out by newer sessions.
