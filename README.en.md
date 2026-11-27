# Handoffctl for Muse (H4M)

[繁體中文](README.md) · [Installation and usage](docs/USAGE.en.md) · [Download the prerelease](https://github.com/LucxXxifer/handoffctl/releases/tag/v0.1.0rc19)

## What Is H4M?

**H4M** is a command-line tool for verifying agent handoffs. The command is `handoffctl`. When Meta Muse AI hands a task to Codex CLI or another agent, you can check whether the prompt and attachments arrived unchanged. If a reply goes missing, look up the original job ID and pick up from the last verified stage.

<a id="muse-secure-vm-setup"></a>

> **Muse Secure VM can be replaced.** On first install, start with `/home/hatch/` and verify an absolute path that persists for the account running the tool. Back up the ledger, original files, and accepted work outside the VM as well.
>
> - **Install the wheel with `uv`:** Set `UV_TOOL_BIN_DIR=$HOME/.local/bin` before installing to put the command at `$HOME/.local/bin/handoffctl`. Use `uv tool dir` to locate the tool environment and check that it persists too.
> - **Run the `.pyz` with Python:** Follow the guide to save it at `$HOME/.local/share/handoffctl/handoffctl.pyz`.

## Three Layers, Three Problems

- **Long-Task Workflow Rules: Pick up without starting over.** Split work into stages and save a checkpoint after accepting each one. If a reply is lost, look up the original job before sending it again.
- **`agent-muse-channel`: Check that the right files arrived.** Bundle the prompt and attachments so the receiving side can check them against the approved originals and report what arrived.
- **Vibe Coding Noise-Reduction Protocol: Keep the prompt from being rewritten.** Meta Muse AI forwards the approved materials unchanged and reports back. Your chosen people or agents plan, execute, and review. Check the agent's own input record to see what it received, not just the bundle.

## Deployment Scenarios

| Where Meta Muse AI sends the task | Resume long tasks | Verify delivery | Keep prompts unchanged |
| --- | --- | --- | --- |
| Muse Secure VM | Pick up from an external checkpoint if the VM is replaced. | Check the prompt and attachments inside the VM. | Check Codex CLI's input record for changes to the prompt. |
| Container | Keep progress and accepted outputs outside the container. | Verify receipt inside the container and return the record before removing it. | Check the prompt against the record from the agent in the container. |
| VPS | Keep progress on the operator's host or verified persistent storage. | Check that the uploaded bundle is complete. | Compare the original prompt with the VPS agent's input record. |
| Another computer | Carry verified work to the new machine. | Receive the same bundle under the same job ID. | Use the same input check even if you switch agents. |

**Verified:** One live Meta Muse AI → Codex CLI route in Muse Secure VM passed a two-stage synthetic task. Resuming from an external checkpoint was verified separately. An in-place VM reboot and end-to-end runs in the other deployments remain untested.

You configure how files move and how the agent starts. H4M does not transfer files or launch agents. You choose the agent, model, and provider.

## Licensing

The source is publicly available for inspection. **For further development or redistribution, request permission from the project rights holder** and follow the terms you receive.
