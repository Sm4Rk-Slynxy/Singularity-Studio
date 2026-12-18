# Security and privacy

Singularity Studio is a single-user desktop service. Run it as an ordinary user on a trusted computer. Keep the loopback binding and browser origin checks enabled. The API has no account login. Other processes on the same machine may access it. Do not expose the port through forwarding, a proxy or a public tunnel.

## Where data goes

- Settings, jobs, uploads, intermediate media, generated videos and optional weights live under the user's home directory in .singularity-studio by default. STUDIO_DATA_DIR can point to a private directory outside the repository. Protect its permissions and backups.
- Saved voices, characters and drafts can also live in browser storage. Clear site data separately when retiring a machine. Keep a backup of anything you need first.
- Configured render and language services may receive images, soundtracks, scripts, lyrics and prompts. Check the destination before uploading. Providers may retain inputs, outputs, logs or workflow metadata. Review exports before sharing.
- Use only trusted executables, plugins, models, libraries and media. The server runs local tools. This distribution does not sandbox them.
- Keep credentials out of URLs, source code, issue reports and screenshots. The optional language key is read at startup and restricted to the configured API endpoints. Rotate exposed credentials immediately.

## Before publishing a change

Use a new repository for the clean distribution. The ignore file allows specific paths only. Review each new file before adding it to that list. Do not force-add private files. Inspect the complete staged diff, run the release checker and review the commit author and email. The checker covers common patterns and approved demo hashes. It cannot identify all personal material or check earlier history.

Enable secret scanning and push protection where available. Update dependencies regularly. Report suspected security problems privately to the maintainer with a minimal synthetic example. Never attach real recordings, settings, credentials, or complete job folders.
