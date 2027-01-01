# Local MCP

A local agent can call approved Python tools without receiving their upstream API credentials. The agent launches an MCP stdio server. A separate Ubuntu service checks the peer's Linux user ID, client token and tool permissions on each request. It stores credentials in a password-encrypted vault and starts locked.

Local MCP includes `count_words` and six [filesystem tools](#filesystem-tools). File access requires a configured directory and individual client grants. A [credentialed example](tests/fixtures/get_title.py) uses a synthetic upstream in tests. No external integration is enabled by default.

[Install on Ubuntu](#ubuntu-desktop-installation) · [Build a Snap](#build-a-snap) · [Private tools](#private-tools) · [Add a tool](#add-a-tool) · [Update a running Ubuntu service](#update-a-running-ubuntu-service) · [Grant and verify access](#grant-and-verify-access)

## Run locally without installing a service

From the project root on a Linux desktop with Python 3.12–3.14 and uv, run the following as a regular user.

```sh
make dev
```

Without Make, run `uv run --locked --python /usr/bin/python3 local-mcp dev`.

The server runs in the foreground and opens the desktop UI. Set a development password, then use **Clients → Create client** to issue a token for your own account and grant count_words. On desktops with a system tray, closing the window leaves the development server running. Choose **Lock and quit** or press Ctrl+C in the terminal to stop it. The encrypted vault persists in ~/.local-mcp-dev/. Restart to pick up changes in tools/.

Open **Clients → Connect agent** and select **Copy JSON** for this checkout’s configuration. Configure your agent to launch the absolute path to this checkout's .venv/bin/local-mcp with arguments `["stdio", "--dev"]`. Provide LOCAL_MCP_TOKEN through the agent's private environment settings. Use the same Linux account and HOME for both processes.

**Use test credentials only.** This mode allows the agent and operator to share a Linux account and loads code directly from your checkout. The installed service keeps its separate account and socket checks.

## Development

Run `make` or `make help` for the complete command list. Development targets use uv with /usr/bin/python3 by default. Override it with a supported interpreter, for example `make dev PYTHON=3.12`. Release builds always use the system interpreter.

| Command | Purpose |
| --- | --- |
| `make snap` | Build a classic installer Snap in `dist/` |
| `make sync` | Install dependencies from uv.lock |
| `make tools` | Import and validate bundled and configured private tools |
| `make check` | Run lint, formatting checks, tool validation and all tests |
| `make test-ui` / `make test-mcp` | Run a focused test suite |
| `make test PYTEST_ADDOPTS="-k delete_client"` | Filter tests by name |
| `make format` | Apply Ruff formatting |
| `make clean` | Remove release build and test caches while preserving .venv and both vaults |

For manual stdio connections use `make dev-stdio` or `make stdio` with LOCAL_MCP_TOKEN supplied through the environment. Keep the direct executable paths in agent configurations to avoid Make output on the protocol stream.

The [Tests workflow](.github/workflows/tests.yml) runs on pull requests, pushes to `main` and manual dispatch. It runs `make sync`, `make check` and `make check-units` on Ubuntu 24.04. Qt tests run offscreen. The job verifies staged units without installing or starting the service.

Run tests as a regular user. The integration test binds private temporary Unix sockets and launches a real MCP SDK client and server. It substitutes the current UID for the separate installation accounts only in the test. No production vault or API key is needed.

## Ubuntu Desktop installation

If you saw `id: 'desktopuser': no such user`, the example used a placeholder. **Keep your existing desktop account.** The commands below use `$(id -un)` to read its name. If the build already succeeded, skip to step 2. You can retry without uninstalling.

### 1. Prepare Ubuntu Desktop

Open a terminal as the desktop user who will manage the vault (the **operator**). This account needs sudo access. Run the commands from the root of a trusted Local MCP checkout containing `Makefile` and `uv.lock`. The agent must have no write access to it.

On Ubuntu Desktop 24.04 with systemd, install the prerequisites and check the system Python version. Release builds require Python 3.12–3.14 at `/usr/bin/python3`. The build installs Qt from the lockfile.

```sh
sudo apt update
sudo apt install make python3 curl ca-certificates libxcb-cursor0
/usr/bin/python3 --version
uv --version
```

If `uv` is missing, use the [official uv installer](https://docs.astral.sh/uv/getting-started/installation/) as your desktop user.

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv --version
```

### 2. Create or choose an agent account

The **agent** runs your AI client and its MCP child. It needs a separate, unprivileged Linux account. Check your desktop username and whether the proposed agent name is taken.

```sh
id -un
id agentuser
```

If `id agentuser` reports **no such user**, create it with Ubuntu's [adduser](https://manpages.ubuntu.com/manpages/noble/man8/adduser.8.html). This creates a home directory and leaves password login disabled. You can start a shell for it from the operator account in step 4.

```sh
sudo adduser --disabled-password --comment "Local MCP agent" agentuser
```

If the name is taken, reuse it only if it already belongs to your dedicated agent. Otherwise choose a fresh name and replace `agentuser` throughout these steps, including the creation command.

```sh
id
id agentuser
```

Check that the UIDs are different and neither is zero. The agent must have no sudo privileges, Docker access or access to your desktop session. The installer rejects agents in `sudo`, `docker`, `lxd` or `local-mcp-admin`. Leave the `local-mcp` service account and the `local-mcp`, `local-mcp-admin` and `local-mcp-agent` groups for the installer to create.

### 3. Install and check the service

Run Make as the operator. **Do not run `sudo make install`**. Make checks the account names, builds the release, verifies the systemd units and invokes sudo for `scripts/install`. Enter your operator password when prompted.

```sh
make install OPERATOR="$(id -un)" AGENTS=agentuser
make status
```

For multiple agents, repeat step 2 for each account and supply all names together, for example `AGENTS="agent1 agent2"`.

The installer copies the release and reviewed tools to `/opt/local-mcp`, installs the desktop launchers and starts the service locked. Expect `local-mcp.service` and both sockets to be active. If a unit fails, run `make logs`.

**Sign out of Ubuntu and sign back in** to pick up the new groups. Restart any existing agent sessions too. In a fresh desktop terminal, verify that the first command lists `local-mcp-admin` and the second lists `local-mcp-agent`.

```sh
id -nG
sudo -iu agentuser id -nG
```

Local MCP starts automatically at desktop login. If you need to reopen it, use the application launcher or `make ui` from your normal desktop terminal. Avoid launching the UI with `sg` or `sudo`. GNOME can deny access to desktop settings in those sessions, leaving the system title bar without its close button. If that happens, choose **Lock and quit**, sign out fully and sign back in.

### 4. Unlock the vault and connect the agent

1. Open **Local MCP** from the desktop launcher or wait for its login prompt. Choose a long, unique passphrase. There is no password reset.
2. Skip this step for `count_words`. Optionally add global templates under **Variables** for values you want to reuse. Input is masked by default. Select **Show** to see what you type, for example a folder path. Saved values are hidden by default. The service injects only the declared names into each tool's context. Missing client values disable the corresponding tools for that client.
3. Under **Clients**, select **Create client**, enter a label, choose the agent account and grant count_words. Save the token immediately. It is shown once. Each client should have its own token.
4. Open **Clients → ⋯ → Connect agent** for the selected client. Select **Copy JSON** to copy the server settings without the token. Configure the agent's private secret input to set LOCAL_MCP_TOKEN for its MCP child. Run the agent under the selected agent account. A typical stdio configuration, with the token supplied separately by the launcher, is shown below.

```json
{
  "mcpServers": {
    "local": {
      "command": "/usr/local/bin/local-mcp",
      "args": ["stdio"]
    }
  }
}
```

To start the agent manually, open a separate terminal and switch to its account.

```sh
sudo -iu agentuser
id -un
```

Check that the output is `agentuser`. Install or launch your AI client in this account using its own home directory and the configuration above. Local MCP does not install the AI client. With the vault unlocked, ask the client to call `count_words` with `{"text":"hello world"}`. Expect `{"count":2}`. Run `exit` to return to the operator shell when finished.

In **Clients**, use **Edit permissions** to change grants. Check a group to grant all its actions, or click its arrow or name to expand it and choose individual actions. A partially checked group has some actions selected. Search and **Selected only** expand matching groups and limit group checkboxes to the matching actions. Hover over a tool to read its docstring. Search by name or description, or enter several words to match all of them. Bulk selection and clearing apply only to the filtered list. **Selected only** lets you review grants before saving. Clear the search to review all selected tools. Newly added tools require an explicit grant.

To remove an active or revoked client, open **Clients → ⋯ → Delete client** and confirm. This removes its record and permissions from the vault and invalidates its token. **Revoke token** keeps the client listed. Neither action can undo a request already sent upstream.

Ensure your client forwards LOCAL_MCP_TOKEN to the child. Never put it in command arguments or a shared repository. Refresh discovery after unlocking or changing permissions. Rotation requires replacing the token and restarting the child. Revocation prevents further calls. Anyone able to act as that agent user and read its token can exercise its grants.

### Test the installed service from a terminal

You can verify the installed MCP server without setting up an AI client. Unlock the vault and create a temporary client for `agentuser` with only `count_words` selected. Keep the token local. From the checkout in your **operator** terminal run the following.

```sh
make test-installed AGENT=agentuser
```

Enter your Ubuntu password if sudo asks, then paste the temporary client token at the hidden prompt. The command runs the installed Python interpreter as the agent, checks access to the admin socket and directories, and uses the MCP SDK to launch the installed stdio server. Expect four PASS lines covering permissions, discovery, word count and invalid input. Check `make logs` as the operator for the agent UID and the call outcomes. Delete the temporary client when finished. This test leaves the service running.

## Build a Snap

Run the build as a regular user on the target Ubuntu release and architecture with the [build prerequisites](#1-prepare-ubuntu-desktop). The package includes the locked Python environment, Qt, the CLI, desktop launcher, systemd units and the public modules listed in `scripts/pack_snap.py`. It excludes external tool directories, service configuration and vault data. The target needs the same system Python minor version and desktop libraries as the build host.

```sh
sudo apt install snapd squashfs-tools
make snap
```

This is a local [classic Snap](https://documentation.ubuntu.com/security/security-features/privilege-restriction/snap-confinement/) installer. It has host access and installs the native systemd service under its dedicated account. Only install a build you trust. The `--dangerous` flag allows an unsigned local archive. After [preparing the agent account](#2-create-or-choose-an-agent-account), use the exact filename printed by the build and replace `agentuser` with your agent account.

```sh
sudo snap install --classic --dangerous ./dist/local-mcp_0.1.0_amd64.snap
sudo /snap/bin/local-mcp.setup "$(id -un)" agentuser
systemctl status local-mcp.service
```

Pass all agent account names to setup. Sign out and back in, then [unlock and connect](#4-unlock-the-vault-and-connect-the-agent). Use `local-mcp.ui` to open the dashboard or `local-mcp stdio` to connect an agent. The native launchers remain available under `/usr/local/bin`.

Setup copies the service to `/opt/local-mcp`. After updating the Snap, rerun setup to deploy the new version. Setup replaces any previous native install and starts the vault locked. Use the [service configuration](#installed-service-directory) for private tools. Before removing the Snap, uninstall the native service explicitly. This preserves the vault, configuration and Linux accounts.

```sh
sudo /snap/bin/local-mcp.uninstall
sudo snap remove local-mcp
```

## System tray

Closing the dashboard hides it in the tray in both development and installed modes. **Hiding keeps the vault unlocked and agents connected.** Use the Local MCP tray menu to reopen the dashboard, jump to **Variables**, **Clients** or **Tools**, or choose **Lock vault** to stop access without quitting. Choose **Open dashboard** to unlock again.

The green badge means unlocked, amber means locked or awaiting setup, and red means disconnected or missing vault. The menu shows the exact state. **Lock and quit** closes the operator session and locks its vault. In development this also stops the server. The installed systemd service stays running and locked.

If the desktop has no tray host, closing the development window stops the server. The installed operator window can still be hidden and reopened with the application launcher or `make ui`. If tray support disappears while Local MCP is hidden, the window reopens automatically.

Closing the operator session or restarting the daemon locks the vault. The password dialog appears after desktop login, with no prompt during headless boot. A screen lock alone leaves the session active.

## Client variables

In **Clients → Create client**, select tools and choose **Review variables**. The **Client variables** tab shows how many variables are complete and which tools use each one. For an existing client, open **Clients → ⋯ → Edit variables** or switch to that tab in **Edit permissions**. Tools that require the same name share one value within that client. When creating a client, explicitly choose **Copy global** or **Custom value** for every required name. If no template exists, enter a custom value.

Select **Show values** next to a variable to compare the saved client value with the global template before copying. You can also preview the template during creation or before replacing it under **Variables**. This requires the unlocked operator session. The preview closes after 30 seconds, when you switch tabs or when you select **Hide values**. Viewing a value leaves your selection unchanged.

- **Copy global** copies the template when you save. When editing permissions, newly required names with a template default to this choice.
- **Custom value** sets a private value for this client, even without a template.
- **Keep current** preserves a saved value without revealing it.
- **Unset** is available when editing an existing client. It disables the tools that depend on this variable for this client. Removing the last grant that uses a name also removes its client value.

Editing or deleting a template leaves existing clients unchanged. To rotate a credential, update each affected client and retire the old credential with its provider. To apply an updated template, select **Copy global** again and save. Refresh the agent's tool list after changing availability.

On upgrade, existing clients receive copies of the current global values required by their granted tools present at unlock. The next vault edit persists those copies. Keep the service and UI on the same version. Older releases cannot open a vault saved with client variables.

## Filesystem tools

The six Linux tools in [filesystem.py](tools/filesystem.py) come with Local MCP. If you previously loaded them from a private checkout, remove the duplicate module there. Run `unset LOCAL_MCP_TOOLS_DIR` if that folder is now empty. Existing grants follow tool names.

1. Choose an existing, dedicated data directory. Keep it separate from tool code, source repositories, credentials and the vault. Use a directory controlled by the development or service account. Other processes must not be able to move or modify entries during calls.
2. In **Clients**, create a client or open **Edit permissions**. Under **Filesystem**, check only the actions it needs. For read-only access, select **list_directory** and **read_file**.
3. Open **Review variables** or **Client variables**. For `FILESYSTEM_ROOT`, select **Custom folder** if prompted, then **Choose folder…** or type the absolute path. You can also copy an existing global template. Shell variables and `~` do not expand.
4. Save and refresh the MCP client. All selected actions use that one folder. Adding another action keeps the folder. Removing the last action clears the client’s folder setting. Clients pointed at the same folder share files.

For development, create a private directory and copy the printed path into the variable.

```sh
install -d -m 700 "$HOME/mcp-data"
realpath "$HOME/mcp-data"
```

For the installed Ubuntu service, home directories are hidden and most system paths are read-only. After installation, create a dedicated subdirectory and set `FILESYSTEM_ROOT` to `/var/lib/local-mcp/files`. Never select the parent state directory containing the vault.

```sh
sudo install -d -o local-mcp -g local-mcp -m 700 /var/lib/local-mcp/files
```

| Tool | Example arguments | What it does |
| --- | --- | --- |
| `list_directory` | `{"path":"."}` | List the root or a relative folder. Directory names end with a slash. |
| `create_directory` | `{"path":"notes"}` | Create one folder in an existing parent. |
| `create_file` | `{"path":"notes/a.txt","content":"hello"}` | Create a file without overwriting. |
| `read_file` | `{"path":"notes/a.txt"}` | Return text in `content`. |
| `update_file` | `{"path":"notes/a.txt","content":"new text"}` | Replace an existing file in full. |
| `delete_path` | `{"path":"notes/a.txt"}` | Permanently delete a file or an empty folder. |

Pass relative paths without trailing slashes. The tools reject absolute paths, empty components, parent traversal, symlinks and the filesystem root. They use Linux directory descriptors and mount IDs from `/proc/self/fdinfo`. They skip special files and reject multiply linked files. Names beginning with `.mcp-` are reserved for temporary writes.

Reads and new content are limited to 64 KiB of UTF-8. Updates replace the file with a private file owned by the service account. They do not preserve permissions or metadata. Update and delete can affect existing files even when their old contents exceed the read limit or are binary. Listings are limited to 5,000 visible entries and 500,000 encoded bytes. Calls use a nonblocking directory lock. Concurrent calls may fail while another operation is in progress. Check state before retrying a mutation after a timeout.

## Private tools

Keep private Python files in a separate directory outside this checkout. You can use a local folder or a checkout of a private GitHub repository. For GitHub, clone once with your own Git credentials as the operator. Replace `OWNER/REPO` with your repository.

```sh
(umask 077 && git clone git@github.com:OWNER/REPO.git "$HOME/private-mcp")
```

**Review every tool before loading it.** Validation executes Python code. Installed tools run inside the credential service. Keep credentials in the vault and out of source files and docstrings. Authorized MCP clients receive tool descriptions.

Point `LOCAL_MCP_TOOLS_DIR` at the folder containing the Python files. For example, if the private repository has a `tools/` subdirectory, run these commands in the Local MCP checkout.

```sh
export LOCAL_MCP_TOOLS_DIR="$HOME/private-mcp/tools"
make tools
make dev
```

For a flat folder, set the variable to that folder directly. The loader combines the bundled tools with the top-level `.py` files in one external folder. Both locations use the [same tool format](#add-a-tool). Missing or empty external folders, symlinks and duplicate names fail validation. No dependencies are installed from the external folder.

Open **Tools** to search and read the docstrings, then grant access under **Clients**. For development, restart after editing files. For Git updates, fetch and review the changes in the private checkout before applying them. Local MCP never fetches updates on startup.

### Installed service directory

The daemon reads `LOCAL_MCP_TOOLS_DIR` from `/etc/local-mcp/config.json` at startup. A missing key or empty string loads only the installed modules. Setup and upgrades preserve this setting. Use an absolute path outside home directories. The folder, files and all parent directories must be root-owned, free of symlinks and protected from group and other writes. The `local-mcp` account needs directory traversal and read access.

For example, copy a reviewed module into a dedicated directory. Replace `my_tools.py` with your module name.

```sh
sudo install -d -o root -g local-mcp -m 750 /etc/local-mcp/tools
sudo install -o root -g local-mcp -m 640 "$HOME/private-mcp/tools/my_tools.py" /etc/local-mcp/tools/
sudoedit /etc/local-mcp/config.json
```

Set the following key in the existing JSON object. Preserve your actual operator and agent IDs.

```json
{
  "operator": 1000,
  "agents": [1001],
  "LOCAL_MCP_TOOLS_DIR": "/etc/local-mcp/tools"
}
```

Restart with `sudo systemctl restart local-mcp.service` after changing the directory or its modules. The vault locks on restart. Check `systemctl status local-mcp.service`, unlock the dashboard and review **Tools**. A missing or empty configured folder, unsafe path, duplicate module or duplicate tool name prevents startup. Set the key back to `""` to disable the extra directory. Review grants before reusing old tool names.

**Migrating from install-time copies.** An exported shell variable still tells `make install` to copy additional modules into `/opt/local-mcp/tools`. To switch to the persistent directory, run `unset LOCAL_MCP_TOOLS_DIR` and reinstall once to clear old copies before enabling the JSON setting. Keep the variable unset for subsequent installs. Loading the same tools from both locations causes duplicate registrations.

## Add a tool

Run commands from the project root as the operator. The server discovers Python files once at startup. You do not need to edit a registry or the MCP server.

### 1. Group related tools in a Python module

Save this example as `tools/text_stats.py`. It works without a credential or network connection.

```python
from local_mcp.tools_api import ToolContext, ToolResult, tool


class Count(ToolResult):
    count: int


@tool()
async def count_lines(ctx: ToolContext, text: str) -> Count:
    """Count lines in a block of text."""
    return Count(count=len(text.splitlines()))


@tool()
async def count_characters(ctx: ToolContext, text: str) -> Count:
    """Count characters in a block of text."""
    return Count(count=len(text))
```

- Define one or more `@tool()` async functions per file. They can share models and undecorated helpers. Each function keeps its own name, description, required variables and client grants. Moving a function between files preserves grants as long as its name stays the same.
- To group actions in the desktop app, give each the same group identifier, for example `@tool(group="issues", requires=("ISSUES_KEY",))`. Group identifiers follow tool naming rules. The client sets each shared variable once. Agents discover and call each granted action by its existing name.
- Use unique module filenames and unique tool names across bundled and external folders. Each filename stem and function name must start with a lowercase letter and contain only lowercase letters, digits and underscores, up to 64 characters. The filename can differ from the tool names.
- Put modules directly in the tools folder. The loader imports every top-level Python file and rejects symlinks, files without tools and imported decorated functions. Keep tests outside this folder.
- Start with `ctx: ToolContext`. The server supplies it. Give each public argument a type and no default value. The docstring becomes the description the agent sees.
- Use `ToolResult` for the return model and nested models. It enables strict validation and forbids extra fields. Return an instance of the declared model. When upgrading existing tools, replace plain `BaseModel` bases with `ToolResult`.
- Keep all fields required, including nullable fields. Omit aliases, defaults and default factories. Use JSON scalars, lists, string-keyed dictionaries or nested models. Registration checks that validation and serialization publish the same schema. Descriptions and schemas are visible to agents.
- If a tool needs a new runtime package, use `uv add package-name` with the actual package name. Include the updated `pyproject.toml` and `uv.lock` with the change.

### 2. Declare credentials only if needed

For an API integration, start from [the complete get_title example](tests/fixtures/get_title.py). Save it as `tools/get_title.py` and adapt the example host, path and response fields to your API. The placeholder host is for tests.

```python
@tool(requires=("ISSUES_KEY",), origin="https://issues.example.com")
async def get_title(ctx: ToolContext, issue: int) -> Title:
    """Read an issue title."""
    data = await ctx.http.get_json(f"/issue/{issue}", bearer=ctx.secret("ISSUES_KEY"))
    return Title(title=data["title"])
```

Keep the comma in a one-item `requires` tuple. Declare variable names in code and enter their values in the desktop UI. Never put the actual key in source, agent arguments or returned data. The HTTP helper supports bearer-authenticated HTTPS GET requests to the declared host. Use a path starting with `/` and validate caller-controlled identifiers.

### 3. Validate before restarting

**Review the code first.** Validation imports the modules and executes their top-level code. Installed tools run inside the credential service.

```sh
make tools
make check
```

Look for `count_lines` in the output of `make tools`. This checks the checkout, without changing the running server. An invalid module stops startup. Both `make tools` and the daemon report the module name and failure category. Invalid filenames appear as `<invalid filename>`. Add tests for your tool under `tests/` and use synthetic credentials for API tests.

### 4. Reload the development server

If you use `make dev`, choose **Lock and quit** in the tray or press Ctrl+C in its terminal. Closing the dashboard may leave the old server running. Start it again with `make dev`, unlock the development vault and [grant access](#grant-and-verify-access). Development and installed instances have separate vaults and client permissions.

## Update a running Ubuntu service

**Use `make install` for new, modified or removed tools.** The service loads a copy from `/opt/local-mcp/tools/`. Neither `make restart` nor reopening the UI copies changes from your checkout.

1. Run `make tools` and `make check` in the reviewed checkout on the target machine. Check that the list includes **all** tools you want to keep. Installation replaces the entire tool directory under `/opt/local-mcp`. The separate directory configured in `config.json` remains in place.
2. Use the same operator and **all** agent accounts from the original installation. If you need to check them, run `cat /etc/local-mcp/config.json` and look up each numeric UID with `id -nu UID`. Replace the example names below.
3. Allow a short interruption. The update stops the daemon and sockets, interrupts running calls and starts the service locked. Wait for important calls to finish. Choose **Lock and quit** in the installed dashboard to close the old UI.
4. Run the following as the operator. Make builds the release, verifies the systemd units and requests sudo for installation.

```sh
make install OPERATOR="$(id -un)" AGENTS=agentuser
make status
make ui
```

**Upgrading to local protocol v2** requires restarting each running `local-mcp stdio` child. After opening the updated UI and unlocking the vault, restart the MCP connection in each agent or relaunch the agent, then refresh its tool list. The daemon rejects unversioned and v1 messages. Existing tokens still work.

For multiple agent accounts, use `make install OPERATOR="$(id -un)" AGENTS="agent1 agent2"`. The installer restarts the daemon and preserves the vault, client tokens and existing grants. Grants follow tool names, so give a tool a new name if it gains broader powers. Reusing an old name can restore access for clients that still have that grant.

## Grant and verify access

1. Unlock the correct vault. Open **Tools** and find the new tool. **Ready** and **Missing** show global template coverage. You can also supply values directly for the client.
2. Open **Clients → ⋯ → Edit permissions** for the intended client. Search for the tool, check it, review **Client variables** and click **Save permissions**. Repeat only for clients that need access. An existing client can keep its token.
3. Refresh the agent’s MCP tool list or reconnect its MCP client. For the example, call `count_lines` with `{"text":"first\nsecond"}`. Expect `{"count":2}`.

If the tool appears in `make tools` but is absent from **Tools**, check which instance you opened and whether it was updated. For an installed service, inspect `make status` and `make logs`. If startup fails after an update, restore the last working checkout, including its lockfile, and rerun the same install command. If the dashboard shows **Ready** but the agent cannot see the tool, check the client token, Linux account, grants and client variables.

### Large tool lists

MCP clients should follow `nextCursor` on `tools/list` until it is absent. The daemon returns up to 512 tools per page in name order and caps each local reply at 1 MiB. A single schema that cannot fit returns `too_large`. Each page requires fresh authorization. Restart discovery from the first page after a vault edit, lock or daemon restart.

The dashboard fetches metadata in chunks after a successful unlock or edit. If refresh fails after a save, copy any one-time token shown and reconnect to check the saved state before repeating the change. Each individual grant update still needs to fit in one request.

## Operations

- Use `make ui` to open the installed desktop window. Inspect service and socket status with `make status`. Use `make logs` for recent events or `make follow` to stream them. The daemon accepts local Unix sockets only.
- In the service journal, match `request` to a local reply. Audit events include the timestamp, peer UID, operation, elapsed milliseconds and outcome. The daemon adds the client ID after authentication and the tool name after authorization. A dash indicates no approved identifier. A saved vault change has `committed=1`. Successful status polls are omitted.
- For an offline backup, lock the vault and stop all units with `make stop`. Preserve /var/lib/local-mcp and /etc/local-mcp with ownership and permissions. Keep backups encrypted and private.
- To restore, stop all units, restore the directory with service ownership and 0700 mode, and check configured numeric UIDs. Keep agents offline until you have reconciled restored grants and rotated affected tokens. Old backups can revive revoked credentials. Start the service with `make start`.
- Update by rebuilding and installing from a reviewed revision. Roll back by rebuilding a compatible previous revision and reinstalling. The installer retains previous code under /opt/local-mcp/release.* and leaves the vault intact.
- Run `make uninstall` to remove installed code, units and launchers. The vault, configuration, users and groups remain.

## Security and validation

The vault uses PyNaCl Argon2id and authenticated encryption. The service retains decrypted data in memory while unlocked. Use encrypted swap. Python cannot guarantee complete memory erasure. The design trusts the operator desktop, root, installed tools and dependencies. It cannot contain malicious Python tools or reverse an upstream action already sent.

Before using real credentials, verify boot, login, desktop prompts, separate-account isolation, backups and uninstall on a disposable Ubuntu VM. 