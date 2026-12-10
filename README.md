# Hermes Xcode ACP Bridge

Run [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) as a custom agent in Xcode. The bridge connects Xcode's Agent Client Protocol (ACP) pipes to `hermes acp` through a raw pseudo-terminal. It forwards permission requests and Xcode's decisions without approving or denying anything itself. If Hermes works when registered directly as an ACP agent, you don't need this bridge.

## Requirements

- macOS with an Xcode version that supports **Add an Agent** in Intelligence settings.
- Python 3.10 or later on the launcher's `PATH`. The bridge uses only the standard library.
- A working Hermes installation with a configured model/provider. Verify it before configuring Xcode:

  ```sh
  hermes acp --check
  ```

  If `hermes` isn't on your shell's `PATH`, try `"$HOME/.local/bin/hermes" acp --check`. This checks that the ACP adapter loads, not that the configured model or provider can answer. See the [Hermes ACP setup guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/acp) if the check fails.

## Install and add the agent to Xcode

From the repository directory, run the following. If you already have a bridge at the install location, back it up first and close any Xcode agent sessions before replacing it.

```sh
mkdir -p "$HOME/.local/bin"
install -m 0755 ./hermes-acp-bridge "$HOME/.local/bin/hermes-acp-bridge"
printf '%s\n' "$HOME/.local/bin/hermes-acp-bridge"
```

1. In Xcode, go to **Settings → Intelligence → Agents → Add an Agent**. See [Apple's setup guide](https://developer.apple.com/documentation/xcode/setting-up-coding-intelligence#Enable-agents) if the option is missing.
2. Name the agent **Hermes Agent**. For the executable, use the **absolute path** printed above, not `~`, a shell alias, or the literal `$HOME`. Leave arguments empty for the standard setup; the bridge already supplies `acp`.
3. Open the Coding Assistant, select Hermes Agent, and start a fresh chat. Verify a read-only prompt first. To exercise edit permissions, ask for a harmless edit in a disposable project and choose **Deny**; confirm the target file stays unchanged. The exact prompt and available choices depend on the ACP client and your existing permission settings.

## Configuration and troubleshooting

- **Hermes launcher:** The bridge uses the executable at `$HOME/.local/bin/hermes` if present, then looks for `hermes` on its `PATH`. If Xcode's environment differs from your terminal, set `HERMES_ACP_HERMES` in the agent environment to the absolute path of the real Hermes executable. This is a path, not a shell command or alias. Bridge arguments are passed after `hermes acp`. The bridge removes inherited `PYTHONPATH` before launching Hermes so an old Xcode entry can't shadow the managed installation's packages.
- **Python not found or too old:** Supply a `PATH` in the agent environment that includes your Python 3.10+ installation. Alternatively, use the absolute Python executable as the agent command and pass the absolute bridge path as the first argument.
- **Debugging:** Set `HERMES_ACP_BRIDGE_DEBUG=1` in the agent environment and start a fresh session. The bridge logs message direction, recognized method names or message type, byte counts, and fixed status messages to stderr. It does not log payloads and writes no traffic logs by default. Hermes's own stderr is separate from the ACP output and follows Hermes's logging settings.
- **Payload handling:** The bridge preserves ACP messages as received, except it fills in a missing `session/prompt` `sessionId` when successful replies identify exactly one session and no session request is pending or left unconfirmed. It never guesses a session ID. Standard ACP attachment blocks pass through; the bridge doesn't read files mentioned in prompt text.
- **Headless clients:** Keep the input pipe open until the final reply. The bridge treats input EOF as a disconnect and may stop before delivering later replies.
- **Removing the bridge:** Remove or update the custom agent entry in Xcode, then remove the installed bridge file (or restore your prior copy). No Hermes configuration or permissions need to change.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The synthetic suite runs the real bridge with fake ACP peers. It checks byte-for-byte Allow and Deny round trips, including overlapping request IDs, plus session inference, launcher selection, large prompts, and metadata-only debugging. It needs neither Xcode nor Hermes and makes no model calls. It's not a substitute for a live Xcode UI check.
