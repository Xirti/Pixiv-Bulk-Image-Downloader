"use strict";

// Account identity, content policy and workspace ownership have independent revisions.
globalThis.AccountSession = class AccountSession {
  logged = null;
  generation = null;
  browsingGeneration = null;
  authState = "unauthenticated";
  browsingPolicyStatus = "ready";
  method = "app";

  transition(data, {scope, active}) {
    const next = new AccountSession();
    next.logged = Boolean(data.loggedIn);
    next.generation = Number.isInteger(data.authorizationGeneration) ? data.authorizationGeneration : null;
    next.browsingGeneration = Number.isInteger(data.browsingGeneration) ? data.browsingGeneration : null;
    next.authState = data.authState || (next.logged ? "authorized" : "unauthenticated");
    next.browsingPolicyStatus = data.browsingPolicyStatus || "ready";
    next.method = data.authMethod || "app";

    const changed = (before, after) => before !== null && after !== null && before !== after;
    const identityChanged = changed(this.generation, next.generation);
    const loginChanged = changed(this.logged, next.logged);
    const scopeChanged = typeof scope === "string" && typeof data.workspaceScope === "string"
      && scope !== data.workspaceScope;
    const lost = this.logged === true && !next.logged;
    const resetAccount = lost || identityChanged;
    const resetDownloads = !resetAccount && (scopeChanged || loginChanged);
    const resetBrowsing = !resetAccount && changed(this.browsingGeneration, next.browsingGeneration);

    let workspace = "keep";
    if (active && (identityChanged || scopeChanged || loginChanged)) {
      const adopt = scopeChanged && !identityChanged && this.logged === next.logged
        && data.workspacePriorScope === scope;
      workspace = adopt ? "adopt" : "reload";
    }
    return {next, lost, resetAccount, resetDownloads, resetBrowsing, workspace};
  }

  async apply(data, {workspace, downloads, show, accountChanged, browsingChanged, restore}) {
    const change = this.transition(data, workspace);
    // Revoke old writers before publishing the new identity to any view.
    if (change.workspace === "reload") workspace.reset();
    if (change.resetDownloads) downloads.reset();
    Object.assign(this, change.next);
    show(data, change.resetAccount);
    if (change.resetAccount) accountChanged(change.lost ? "Pixiv 已断开" : "Pixiv 账号已更改");
    else if (change.resetBrowsing) browsingChanged();
    if (change.workspace !== "keep") await restore(change.workspace);
  }
};
