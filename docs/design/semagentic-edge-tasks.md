# Semagentic tasks

Changes the hosted service needs from semagentic. Each one is written for whoever works in the semagentic repo. Each names no hosting vendor, and a self-hosting admin could use it too.

## Store a key from the command line

**What is missing.** A key gets into a project's store in two ways today: the editor's **Manage secrets** dialog, and `tools/import_secrets_to_os_keychain.py`, which ships only with a source checkout. Nothing in a release install writes a key without someone at the editor. This also leaves the brief's gap 1 open: nothing creates a store with a passphrase chosen in advance.

**Who needs it.** The hosted service runs OpenRouter's connect flow on its own servers. When it has the key, its program on the VM has to put that key into the project's store. A self-hoster setting up a server from a script needs the same thing.

**The command, roughly:**

```
semagentic secret set DIR NAME --value-file FILE [--passphrase-file FILE]
```

- Stores one secret, `NAME`, in the store of the project at `DIR`. It leaves every other secret alone. This is unlike the dialog's write, `set_secrets` in `semagentic/secrets.py`, which replaces the whole set and starts the encrypted file fresh.
- Reads the value from `--value-file`, never from the command line, where other users of the machine could see it in the process list. The file follows the `--token-file` rule: one line, owned by the caller, mode 0600.
- Takes the passphrase the way `serve --passphrase-file` does. A passphrase that does not open an existing store changes nothing and exits with code 1.
- When the store does not exist yet, creates it with that passphrase. This closes gap 1.
- Accepts a built-in name such as `ANTHROPIC_API_KEY`, or a custom name under the dialog's naming rules.

**The open design question.** The project may be served while the command runs, and the running gateway already has the store open. The command must either hand the value to the running server, or be safe to run beside it, with the gateway picking up the new value. Semagentic decides which.

**How the hosted service uses it.** Its VM agent writes the key to a memory-only file with mode 0600, runs the command with the project's passphrase file, and deletes the value file. For an admin who unlocks the store themselves, the service holds no passphrase. It can store a key for them only through a running server whose store they have unlocked, which only the first option above allows.

**Related.** OpenRouter as a model provider is a separate semagentic change, already planned.
