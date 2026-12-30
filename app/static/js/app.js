(() => {
  "use strict";

  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.content : "";

  async function apiFetch(url, options) {
    const response = await fetch(url, options);
    if (response.status === 401) window.location.assign("/login");
    return response;
  }

  function headers(isJson) {
    const h = { "X-CSRF-Token": csrfToken };
    if (isJson) h["Content-Type"] = "application/json";
    return h;
  }

  function showGlobalError(msg) {
    const el = document.getElementById("global-error");
    if (!el) return;
    if (!msg) {
      el.textContent = "";
      el.classList.add("hidden");
      return;
    }
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function makeEl(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function appendMessage(container, { role, mode, content, provider, model, sources }) {
    const empty = document.getElementById("empty-state");
    if (empty) empty.remove();

    const article = makeEl("article", `message message-${role} message-mode-${mode}`);
    const header = makeEl("div", "message-header");
    header.appendChild(makeEl("button", "icon-btn copy", "Copy"));
    let roleLabel = "You";
    if (role !== "user") {
      if (mode === "offline_search") roleLabel = "SQLite search";
      else if (mode === "ai_answer") roleLabel = "AI answer";
      else roleLabel = "Error";
    }
    header.appendChild(makeEl("span", "role-label", roleLabel));

    if (mode === "offline_search") {
      header.appendChild(makeEl("span", "mode-tag tag-offline", "SQLite FTS5"));
    } else if (mode === "ai_answer") {
      const label = model ? `${provider} · ${model}` : provider;
      header.appendChild(makeEl("span", "mode-tag tag-ai", label));
    } else if (mode === "error") {
      header.appendChild(makeEl("span", "mode-tag tag-error", "Failed"));
    }

    article.appendChild(header);
    article.appendChild(makeEl("div", "message-body", content));

    if (Array.isArray(sources) && sources.length > 0) {
      const details = makeEl("details", "sources-details");
      details.open = true;
      details.appendChild(makeEl("summary", "", `Sources (${sources.length})`));
      const ul = makeEl("ul", "source-list");
      for (const src of sources) {
        const li = makeEl("li", "source-card");
        const head = makeEl("div", "source-head");
        head.appendChild(makeEl("strong", "source-label", `[${src.source_label}]`));
        head.appendChild(makeEl("span", "", `${src.document_title} (chunk ${src.chunk_index + 1})`));
        li.appendChild(head);
        li.appendChild(makeEl("p", "source-excerpt", src.excerpt));
        ul.appendChild(li);
      }
      details.appendChild(ul);
      article.appendChild(details);
    }

    container.appendChild(article);
    container.scrollTop = container.scrollHeight;
  }

  // Settings page handler
  const settingsForm = document.getElementById("settings-form");
  if (settingsForm) {
    const diagnostic = document.getElementById("diagnostic");
    const notice = document.getElementById("diagnostic-status");
    let settingsVersion = 0;
    settingsForm.addEventListener("input", () => {
      settingsVersion++;
      diagnostic.disabled = true;
      notice.textContent = "Save changes before testing.";
    });
    diagnostic.addEventListener("click", async () => {
      const version = settingsVersion;
      diagnostic.disabled = true;
      const provider = document.getElementById("provider-select").value;
      const send = fields => requestData("/api/inference/diagnostic", {
        method: "POST", headers: headers(true), body: JSON.stringify({provider, ...fields}),
      });
      try {
        const preview = await send({prepare: true});
        if (version !== settingsVersion) return;
        const warning = preview.external ? "External request. This can consume quota." : "Local test only.";
        if (!confirm([warning, provider + " · " + preview.model, preview.instruction, preview.prompt,
                      "32 output tokens. No history or documents. Run once?"].join("\n"))) {
          notice.textContent = "Cancelled before generation.";
          return;
        }
        notice.textContent = "Testing…";
        const result = await send({confirmed: true, preview_id: preview.preview_id});
        notice.textContent = provider + " · " + preview.model + " — " + result.message;
      } catch (error) { notice.textContent = error.message; }
      finally { if (version === settingsVersion) diagnostic.disabled = false; }
    });
    settingsForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const status = document.getElementById("settings-status");
      const btn = document.getElementById("save-settings-btn");
      btn.disabled = true;
      status.className = "status-msg";
      status.textContent = "Saving...";
      try {
        const payload = {
          provider: document.getElementById("provider-select").value,
          external_inference_enabled: document.getElementById("external-enabled").checked,
          top_k: Number(document.getElementById("top-k-input").value),
          max_output_tokens: Number(document.getElementById("max-tokens-input").value),
          theme: document.getElementById("theme-select").value,
        };
        const resp = await apiFetch("/api/settings", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (!resp.ok) {
          status.className = "status-msg err";
          status.textContent = data.error || "Failed to save settings.";
          return;
        }
        document.documentElement.setAttribute("data-theme", payload.theme);
        status.className = "status-msg ok";
        status.textContent = "Settings saved.";
        notice.textContent = "Connectivity unverified.";
        diagnostic.disabled = false;
      } catch (_err) {
        status.className = "status-msg err";
        status.textContent = "Network error while saving settings.";
      } finally {
        btn.disabled = false;
      }
    });
    return;
  }

  // Workspace handlers
  const messagesContainer = document.getElementById("messages-container");
  if (!messagesContainer) return;

  let activeConvId = messagesContainer.dataset.convId ? Number(messagesContainer.dataset.convId) : null;
  const activeProvider = messagesContainer.dataset.provider || "mock";
  let pendingInference = null;
  let activePreviewController = null;
  let activePreviewRequestId = 0;
  let stateEpoch = 0;
  let searchInFlight = false;
  let inferInFlight = false;

  function invalidatePendingPreview() {
    stateEpoch++;
    activePreviewRequestId++;
    if (activePreviewController) {
      activePreviewController.abort();
      activePreviewController = null;
    }
    pendingInference = null;
    if (previewBtn) previewBtn.disabled = true;
    if (previewConfirm) previewConfirm.dataset.previewId = "";
    const bar = document.getElementById("pending-action-bar");
    if (bar) bar.classList.add("hidden");
    const dialog = document.getElementById("preview-dialog");
    if (dialog && typeof dialog.close === "function" && dialog.open) {
      dialog.close();
    }
  }

  // Batch 8: Virtual folders & hierarchical multi-document retrieval selector
  const docListEl = document.getElementById("doc-list");
  const folderTreeContainer = document.getElementById("folder-tree-container");
  const folderBreadcrumbs = document.getElementById("folder-breadcrumbs");
  const uploadFolderInput = document.getElementById("upload-folder-id");
  const uploadTargetHint = document.getElementById("upload-target-hint");
  const newFolderBtn = document.getElementById("new-folder-btn");
  const bulkMoveBar = document.getElementById("bulk-move-bar");
  const bulkMoveCount = document.getElementById("bulk-move-count");
  const bulkMoveTarget = document.getElementById("bulk-move-target");
  const bulkMoveBtn = document.getElementById("bulk-move-btn");
  const bulkMoveClear = document.getElementById("bulk-move-clear");

  let folderData = { folders: [], total_documents: 0, unfiled_count: 0 };
  let activeFolderFilter = docListEl ? (docListEl.dataset.activeFolder || "") : "";
  const sidebarExpandedFolders = new Set();
  const manageSelectedIds = new Set();

  function folderById(fid) {
    return folderData.folders.find(f => String(f.id) === String(fid)) || null;
  }

  function folderPathLabel(fid) {
    const parts = [];
    let cur = fid ? folderById(fid) : null;
    const seen = new Set();
    while (cur && !seen.has(cur.id)) {
      seen.add(cur.id);
      parts.unshift(cur.name);
      cur = cur.parent_id ? folderById(cur.parent_id) : null;
    }
    return parts.length ? parts.join(" / ") : "Root (unfiled)";
  }

  function populateFolderOptions(selectEl, includeRoot = true, excludeIds = new Set()) {
    if (!selectEl) return;
    selectEl.replaceChildren();
    if (includeRoot) {
      const opt = makeEl("option", "", "Root (unfiled)");
      opt.value = "";
      selectEl.appendChild(opt);
    }
    for (const f of folderData.folders) {
      if (excludeIds.has(f.id)) continue;
      const opt = makeEl("option", "", folderPathLabel(f.id));
      opt.value = String(f.id);
      selectEl.appendChild(opt);
    }
  }

  function navigateToFolder(folderVal) {
    const url = new URL(window.location.href);
    url.searchParams.set("dpage", "1");
    if (folderVal === "" || folderVal === null || folderVal === undefined) {
      url.searchParams.delete("folder_id");
    } else {
      url.searchParams.set("folder_id", String(folderVal));
    }
    window.location.href = url.toString();
  }

  function renderBreadcrumbs() {
    if (!folderBreadcrumbs) return;
    folderBreadcrumbs.replaceChildren();
    const allBtn = makeEl("button", activeFolderFilter === "" ? "folder-crumb current" : "folder-crumb", "All");
    allBtn.type = "button";
    allBtn.addEventListener("click", () => navigateToFolder(""));
    folderBreadcrumbs.appendChild(allBtn);

    if (activeFolderFilter === "root") {
      folderBreadcrumbs.appendChild(makeEl("span", "", "/"));
      folderBreadcrumbs.appendChild(makeEl("span", "folder-crumb current", "Unfiled"));
    } else if (activeFolderFilter) {
      const chain = [];
      let cur = folderById(activeFolderFilter);
      const seen = new Set();
      while (cur && !seen.has(cur.id)) {
        seen.add(cur.id);
        chain.unshift(cur);
        cur = cur.parent_id ? folderById(cur.parent_id) : null;
      }
      for (const node of chain) {
        folderBreadcrumbs.appendChild(makeEl("span", "", "/"));
        const isCurrent = String(node.id) === String(activeFolderFilter);
        const btn = makeEl("button", isCurrent ? "folder-crumb current" : "folder-crumb", node.name);
        btn.type = "button";
        if (!isCurrent) btn.addEventListener("click", () => navigateToFolder(node.id));
        folderBreadcrumbs.appendChild(btn);
      }
    }

    if (uploadFolderInput) {
      uploadFolderInput.value = (activeFolderFilter && activeFolderFilter !== "root") ? activeFolderFilter : "";
    }
    if (uploadTargetHint) {
      const target = (activeFolderFilter && activeFolderFilter !== "root")
        ? `Uploads go to "${folderPathLabel(activeFolderFilter)}".`
        : "Uploads go to Root (unfiled).";
      uploadTargetHint.textContent = `${target} Max UTF-8 .txt/.md file.`;
    }
  }

  function renderSidebarFolders() {
    if (!folderTreeContainer) return;
    folderTreeContainer.replaceChildren();

    const unfiledRow = makeEl("div", activeFolderFilter === "root" ? "folder-row active" : "folder-row");
    const unfiledBtn = makeEl("button", "folder-row-name", "Unfiled (root)");
    unfiledBtn.type = "button";
    unfiledBtn.addEventListener("click", () => navigateToFolder("root"));
    unfiledRow.appendChild(unfiledBtn);
    unfiledRow.appendChild(makeEl("span", "folder-row-count", String(folderData.unfiled_count || 0)));
    folderTreeContainer.appendChild(unfiledRow);

    const childrenMap = new Map();
    for (const f of folderData.folders) {
      const key = f.parent_id ?? null;
      if (!childrenMap.has(key)) childrenMap.set(key, []);
      childrenMap.get(key).push(f);
    }

    function appendBranch(parentId, depth) {
      const kids = childrenMap.get(parentId) || [];
      for (const f of kids) {
        const subKids = childrenMap.get(f.id) || [];
        const isExpanded = sidebarExpandedFolders.has(f.id);
        const row = makeEl("div", String(f.id) === String(activeFolderFilter) ? "folder-row active" : "folder-row");
        row.style.paddingLeft = `${0.25 + depth * 0.75}rem`;

        const toggle = makeEl("button", "folder-toggle", subKids.length ? (isExpanded ? "▾" : "▸") : "");
        toggle.type = "button";
        toggle.disabled = !subKids.length;
        toggle.setAttribute("aria-label", isExpanded ? `Collapse ${f.name}` : `Expand ${f.name}`);
        toggle.addEventListener("click", () => {
          if (sidebarExpandedFolders.has(f.id)) sidebarExpandedFolders.delete(f.id);
          else sidebarExpandedFolders.add(f.id);
          renderSidebarFolders();
        });
        row.appendChild(toggle);

        const nameBtn = makeEl("button", "folder-row-name", f.name);
        nameBtn.type = "button";
        nameBtn.title = `${f.name} (${f.total_document_count} docs, ${f.child_folder_count} subfolders)`;
        nameBtn.addEventListener("click", () => navigateToFolder(f.id));
        row.appendChild(nameBtn);

        row.appendChild(makeEl("span", "folder-row-count", String(f.total_document_count)));

        const addSubBtn = makeEl("button", "icon-btn", "+");
        addSubBtn.type = "button";
        addSubBtn.title = `New subfolder inside ${f.name}`;
        addSubBtn.setAttribute("aria-label", `Create subfolder in ${f.name}`);
        addSubBtn.addEventListener("click", async () => {
          const name = prompt(`Subfolder name inside "${f.name}":`);
          if (!name || !name.trim()) return;
          try {
            await requestData("/api/folders", {
              method: "POST",
              headers: headers(true),
              body: JSON.stringify({ name: name.trim(), parent_id: f.id }),
            });
            sidebarExpandedFolders.add(f.id);
            await refreshFolders();
          } catch (err) { showGlobalError(err.message); }
        });
        row.appendChild(addSubBtn);

        const renBtn = makeEl("button", "icon-btn", "✎");
        renBtn.type = "button";
        renBtn.title = `Rename ${f.name}`;
        renBtn.setAttribute("aria-label", `Rename ${f.name}`);
        renBtn.addEventListener("click", async () => {
          const name = prompt("Rename folder:", f.name);
          if (name === null || !name.trim() || name.trim() === f.name) return;
          try {
            await requestData(`/api/folders/${f.id}`, {
              method: "PATCH",
              headers: headers(true),
              body: JSON.stringify({ name: name.trim() }),
            });
            await refreshFolders();
          } catch (err) { showGlobalError(err.message); }
        });
        row.appendChild(renBtn);

        const moveBtn = makeEl("button", "icon-btn", "↗");
        moveBtn.type = "button";
        moveBtn.title = `Move ${f.name}`;
        moveBtn.setAttribute("aria-label", `Move ${f.name}`);
        moveBtn.addEventListener("click", async () => {
          const options = ["0: Root (top-level)"].concat(
            folderData.folders.filter(o => o.id !== f.id).map(o => `${o.id}: ${folderPathLabel(o.id)}`)
          );
          const pick = prompt(`Move "${f.name}" to folder ID (0 for root):\n${options.join("\n")}`, String(f.parent_id || 0));
          if (pick === null) return;
          const parsed = Number(pick.trim());
          if (!Number.isInteger(parsed) || parsed < 0) {
            showGlobalError("Enter a valid folder ID or 0 for root.");
            return;
          }
          try {
            await requestData(`/api/folders/${f.id}`, {
              method: "PATCH",
              headers: headers(true),
              body: JSON.stringify({ parent_id: parsed === 0 ? null : parsed }),
            });
            await refreshFolders();
          } catch (err) { showGlobalError(err.message); }
        });
        row.appendChild(moveBtn);

        const delBtn = makeEl("button", "icon-btn", "×");
        delBtn.type = "button";
        delBtn.title = `Delete ${f.name}`;
        delBtn.setAttribute("aria-label", `Delete ${f.name}`);
        delBtn.addEventListener("click", async () => {
          if (!confirm(`Delete virtual folder "${f.name}"? Contained documents and subfolders will be preserved and moved to the parent folder (or root).`)) return;
          try {
            await requestData(`/api/folders/${f.id}`, {
              method: "DELETE",
              headers: headers(false),
            });
            if (String(activeFolderFilter) === String(f.id)) navigateToFolder("");
            else await refreshFolders();
          } catch (err) { showGlobalError(err.message); }
        });
        row.appendChild(delBtn);

        folderTreeContainer.appendChild(row);
        if (isExpanded && subKids.length) appendBranch(f.id, depth + 1);
      }
    }

    appendBranch(null, 0);
    if (!folderData.folders.length) {
      folderTreeContainer.appendChild(makeEl("div", "empty-inline muted", "No folders yet."));
    }
    populateFolderOptions(bulkMoveTarget, true);
    renderBreadcrumbs();
  }

  async function refreshFolders() {
    try {
      const data = await requestData("/api/folders");
      folderData = data;
      renderSidebarFolders();
    } catch (_err) {
      // Ignore transient failure during initial load
    }
  }

  if (newFolderBtn) {
    newFolderBtn.addEventListener("click", async () => {
      const parentId = (activeFolderFilter && activeFolderFilter !== "root") ? Number(activeFolderFilter) : null;
      const label = parentId ? `inside "${folderPathLabel(parentId)}"` : "at root";
      const name = prompt(`New folder name (${label}):`);
      if (!name || !name.trim()) return;
      try {
        await requestData("/api/folders", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify({ name: name.trim(), parent_id: parentId }),
        });
        if (parentId) sidebarExpandedFolders.add(parentId);
        await refreshFolders();
      } catch (err) { showGlobalError(err.message); }
    });
  }

  function updateBulkMoveBar() {
    if (!bulkMoveBar || !bulkMoveCount) return;
    if (manageSelectedIds.size > 0) {
      bulkMoveCount.textContent = `${manageSelectedIds.size} selected`;
      bulkMoveBar.classList.remove("hidden");
    } else {
      bulkMoveBar.classList.add("hidden");
    }
  }

  document.querySelectorAll(".doc-manage-cb").forEach(cb => {
    cb.addEventListener("change", () => {
      const id = Number(cb.dataset.docId);
      if (cb.checked) manageSelectedIds.add(id);
      else manageSelectedIds.delete(id);
      updateBulkMoveBar();
    });
  });

  if (bulkMoveClear) {
    bulkMoveClear.addEventListener("click", () => {
      manageSelectedIds.clear();
      document.querySelectorAll(".doc-manage-cb").forEach(cb => { cb.checked = false; });
      updateBulkMoveBar();
    });
  }

  async function moveDocIds(ids, targetFolderId) {
    await requestData("/api/documents/move", {
      method: "POST",
      headers: headers(true),
      body: JSON.stringify({
        document_ids: ids,
        folder_id: targetFolderId ? Number(targetFolderId) : null,
      }),
    });
    window.location.reload();
  }

  if (bulkMoveBtn) {
    bulkMoveBtn.addEventListener("click", async () => {
      if (!manageSelectedIds.size) return;
      try {
        await moveDocIds(Array.from(manageSelectedIds), bulkMoveTarget.value || null);
      } catch (err) { showGlobalError(err.message); }
    });
  }

  document.querySelectorAll(".move-doc-btn").forEach(btn => {
    btn.addEventListener("click", async () => {
      const id = Number(btn.dataset.docId);
      const options = ["0: Root (unfiled)"].concat(
        folderData.folders.map(o => `${o.id}: ${folderPathLabel(o.id)}`)
      );
      const pick = prompt(`Move document #${id} to folder ID (0 for root):\n${options.join("\n")}`, "0");
      if (pick === null) return;
      const parsed = Number(pick.trim());
      if (!Number.isInteger(parsed) || parsed < 0) {
        showGlobalError("Enter a valid folder ID or 0 for root.");
        return;
      }
      try {
        await moveDocIds([id], parsed === 0 ? null : parsed);
      } catch (err) { showGlobalError(err.message); }
    });
  });

  // Hierarchical multi-document retrieval scope picker
  const scopePicker = document.getElementById("scope-picker");
  const previewBtn = document.getElementById("preview-ai-btn");
  const scopeToggleBtn = document.getElementById("scope-toggle-btn");
  const scopePopover = document.getElementById("scope-popover");
  const scopeSearch = document.getElementById("scope-search");
  const scopeTreeEl = document.getElementById("scope-tree");
  const scopeCounter = document.getElementById("scope-counter");
  const scopeAllModeBtn = document.getElementById("scope-all-mode-btn");
  const scopeSelectAllBtn = document.getElementById("scope-select-all-btn");
  const scopeClearAllBtn = document.getElementById("scope-clear-all-btn");
  const scopeCancelBtn = document.getElementById("scope-cancel-btn");
  const scopeApplyBtn = document.getElementById("scope-apply-btn");

  let appliedScopeMode = scopePicker ? (scopePicker.dataset.scopeMode || "all") : "all";
  let appliedScopeIds = new Set();
  if (scopePicker && scopePicker.dataset.scopeIds) {
    try {
      const parsed = JSON.parse(scopePicker.dataset.scopeIds);
      if (Array.isArray(parsed)) parsed.forEach(id => appliedScopeIds.add(Number(id)));
    } catch (_e) {}
  }
  let totalDocsCount = scopePicker ? Number(scopePicker.dataset.totalDocs || 0) : 0;
  let missingDocsCount = scopePicker ? Number(scopePicker.dataset.missingCount || 0) : 0;
  let lastQuestionScopeKey = scopePicker ? (scopePicker.dataset.lastQScopeHash || "") : "";
  let currentScopeKey = scopePicker ? (scopePicker.dataset.currentScopeHash || "") : "";
  let scopeChangedSinceLastQuestion = Boolean(
    lastQuestionScopeKey && currentScopeKey && lastQuestionScopeKey !== currentScopeKey
  );
  let scopeSavePending = false;

  function updateFollowUpEligibility() {
    const followCb = document.getElementById("follow-up");
    if (!followCb) return;
    const empty = isEmptySelection(appliedScopeMode, appliedScopeIds);
    const eligible = !empty && Boolean(lastQuestionScopeKey) && !scopeChangedSinceLastQuestion;
    followCb.disabled = !eligible;
    if (!eligible) followCb.checked = false;
    followCb.title = eligible
      ? "Include previous question from the same retrieval scope."
      : "Unavailable: previous question has a different or unknown scope.";
  }

  let draftScopeMode = appliedScopeMode;
  let draftScopeIds = new Set(appliedScopeIds);
  let scopeDocsCache = [];
  const scopeExpandedFolders = new Set();
  let scopeLoaded = false;

  function isEmptySelection(mode, idsSet) {
    return mode === "selected" && idsSet.size === 0;
  }

  function updateScopeTriggerAndButtons() {
    if (!scopeToggleBtn) return;
    const empty = isEmptySelection(appliedScopeMode, appliedScopeIds);
    scopeToggleBtn.disabled = scopeSavePending;
    scopeToggleBtn.classList.toggle("is-empty", empty);
    if (appliedScopeMode === "all") {
      scopeToggleBtn.textContent = "All documents";
    } else if (empty) {
      scopeToggleBtn.textContent = missingDocsCount > 0
        ? `0 documents selected (${missingDocsCount} missing)`
        : "0 documents selected";
    } else {
      const totalLabel = totalDocsCount || appliedScopeIds.size;
      const missingSuffix = missingDocsCount > 0 ? ` (${missingDocsCount} missing)` : "";
      scopeToggleBtn.textContent = `${appliedScopeIds.size} of ${totalLabel} documents${missingSuffix}`;
    }
    const sendButton = document.getElementById("send-btn");
    if (sendButton && !searchInFlight) {
      sendButton.disabled = empty || scopeSavePending;
      sendButton.title = empty ? "Select at least one document to enable search." : "";
    }
    if (empty && previewBtn) {
      previewBtn.disabled = true;
    }
    updateFollowUpEligibility();
  }

  function updateScopeCounter() {
    if (!scopeCounter) return;
    if (draftScopeMode === "all") {
      scopeCounter.textContent = `All documents (${totalDocsCount})`;
    } else {
      scopeCounter.textContent = `${draftScopeIds.size} of ${totalDocsCount} documents selected`;
    }
  }

  function getDescendantDocIds(folderId) {
    const folderIds = new Set([folderId]);
    let changed = true;
    while (changed) {
      changed = false;
      for (const f of folderData.folders) {
        if (f.parent_id !== null && folderIds.has(f.parent_id) && !folderIds.has(f.id)) {
          folderIds.add(f.id);
          changed = true;
        }
      }
    }
    return scopeDocsCache.filter(d => d.folder_id !== null && folderIds.has(d.folder_id)).map(d => d.id);
  }

  function ensureDraftSelectedSet() {
    if (draftScopeMode === "all") {
      draftScopeMode = "selected";
      draftScopeIds = new Set(scopeDocsCache.map(d => d.id));
    }
  }

  function renderScopeTree() {
    if (!scopeTreeEl) return;
    scopeTreeEl.replaceChildren();
    const filterTerm = (scopeSearch ? scopeSearch.value : "").trim().toLowerCase();

    const folderKidsMap = new Map();
    for (const f of folderData.folders) {
      const key = f.parent_id ?? null;
      if (!folderKidsMap.has(key)) folderKidsMap.set(key, []);
      folderKidsMap.get(key).push(f);
    }
    const docsByFolder = new Map();
    for (const d of scopeDocsCache) {
      const key = d.folder_id ?? null;
      if (!docsByFolder.has(key)) docsByFolder.set(key, []);
      docsByFolder.get(key).push(d);
    }

    function folderMatchesFilter(f) {
      if (!filterTerm) return true;
      if (f.name.toLowerCase().includes(filterTerm)) return true;
      if ((docsByFolder.get(f.id) || []).some(d => d.title.toLowerCase().includes(filterTerm))) return true;
      return (folderKidsMap.get(f.id) || []).some(folderMatchesFilter);
    }

    function renderDocRow(doc, depth) {
      const row = makeEl("div", "scope-node-row");
      row.style.paddingLeft = `${depth * 0.9 + 1.15}rem`;
      const cb = makeEl("input");
      cb.type = "checkbox";
      cb.id = `scope-doc-${doc.id}`;
      cb.checked = draftScopeMode === "all" || draftScopeIds.has(doc.id);
      cb.addEventListener("change", () => {
        ensureDraftSelectedSet();
        if (cb.checked) draftScopeIds.add(doc.id);
        else draftScopeIds.delete(doc.id);
        updateScopeCounter();
        renderScopeTree();
      });
      row.appendChild(cb);
      const lbl = makeEl("label", "scope-node-label", `${doc.title} · #${doc.id}`);
      lbl.htmlFor = cb.id;
      row.appendChild(lbl);
      scopeTreeEl.appendChild(row);
    }

    function renderFolderBranch(parentId, depth) {
      const kids = folderKidsMap.get(parentId) || [];
      for (const f of kids) {
        if (!folderMatchesFilter(f)) continue;
        const descIds = getDescendantDocIds(f.id);
        const selectedCount = draftScopeMode === "all"
          ? descIds.length
          : descIds.filter(id => draftScopeIds.has(id)).length;
        const isExpanded = Boolean(filterTerm) || scopeExpandedFolders.has(f.id);

        const row = makeEl("div", "scope-node-row");
        row.style.paddingLeft = `${depth * 0.9}rem`;

        const toggle = makeEl("button", "folder-toggle", isExpanded ? "▾" : "▸");
        toggle.type = "button";
        toggle.setAttribute("aria-label", isExpanded ? `Collapse ${f.name}` : `Expand ${f.name}`);
        toggle.addEventListener("click", () => {
          if (scopeExpandedFolders.has(f.id)) scopeExpandedFolders.delete(f.id);
          else scopeExpandedFolders.add(f.id);
          renderScopeTree();
        });
        row.appendChild(toggle);

        const cb = makeEl("input");
        cb.type = "checkbox";
        cb.id = `scope-folder-${f.id}`;
        if (descIds.length > 0 && selectedCount === descIds.length) {
          cb.checked = true;
          cb.indeterminate = false;
        } else if (selectedCount > 0 && selectedCount < descIds.length) {
          cb.checked = false;
          cb.indeterminate = true;
        } else {
          cb.checked = false;
          cb.indeterminate = false;
        }
        cb.disabled = descIds.length === 0;
        cb.addEventListener("change", () => {
          ensureDraftSelectedSet();
          if (cb.checked) descIds.forEach(id => draftScopeIds.add(id));
          else descIds.forEach(id => draftScopeIds.delete(id));
          updateScopeCounter();
          renderScopeTree();
        });
        row.appendChild(cb);

        const lbl = makeEl("label", "scope-node-label", f.name);
        lbl.htmlFor = cb.id;
        row.appendChild(lbl);
        row.appendChild(makeEl("span", "scope-node-count", `${selectedCount}/${descIds.length}`));
        scopeTreeEl.appendChild(row);

        if (isExpanded) {
          renderFolderBranch(f.id, depth + 1);
          const directDocs = (docsByFolder.get(f.id) || []).filter(
            d => !filterTerm || d.title.toLowerCase().includes(filterTerm)
          );
          for (const d of directDocs) renderDocRow(d, depth + 1);
        }
      }
    }

    renderFolderBranch(null, 0);

    const rootDocs = (docsByFolder.get(null) || []).filter(
      d => !filterTerm || d.title.toLowerCase().includes(filterTerm)
    );
    if (rootDocs.length > 0) {
      const heading = makeEl("div", "scope-node-row muted small", "Unfiled (root)");
      scopeTreeEl.appendChild(heading);
      for (const d of rootDocs) renderDocRow(d, 0);
    }

    if (!scopeTreeEl.children.length) {
      scopeTreeEl.appendChild(makeEl("div", "empty-inline muted", "No matching folders or documents."));
    }
    updateScopeCounter();
  }

  async function ensureScopeDataLoaded() {
    if (scopeLoaded) return;
    const [foldersRes, docsRes] = await Promise.all([
      requestData("/api/folders"),
      requestData("/api/documents/all-ids"),
    ]);
    folderData = foldersRes;
    scopeDocsCache = docsRes.documents || [];
    totalDocsCount = docsRes.total || scopeDocsCache.length;
    scopeLoaded = true;
  }

  function closeScopePopover() {
    if (!scopePopover || !scopeToggleBtn) return;
    scopePopover.classList.add("hidden");
    scopeToggleBtn.setAttribute("aria-expanded", "false");
  }

  if (scopeToggleBtn && scopePopover) {
    scopeToggleBtn.addEventListener("click", async () => {
      if (scopeSavePending) return;
      if (!scopePopover.classList.contains("hidden")) {
        draftScopeMode = appliedScopeMode;
        draftScopeIds = new Set(appliedScopeIds);
        closeScopePopover();
        return;
      }
      try {
        await ensureScopeDataLoaded();
      } catch (err) {
        showGlobalError(err.message);
        return;
      }
      draftScopeMode = appliedScopeMode;
      draftScopeIds = new Set(appliedScopeIds);
      renderScopeTree();
      scopePopover.classList.remove("hidden");
      scopeToggleBtn.setAttribute("aria-expanded", "true");
      if (scopeSearch) scopeSearch.focus();
    });

    scopePopover.addEventListener("keydown", e => {
      if (e.key === "Escape") {
        draftScopeMode = appliedScopeMode;
        draftScopeIds = new Set(appliedScopeIds);
        closeScopePopover();
        scopeToggleBtn.focus();
      }
    });
  }

  scopeSearch?.addEventListener("input", () => renderScopeTree());
  scopeAllModeBtn?.addEventListener("click", () => {
    draftScopeMode = "all";
    draftScopeIds = new Set();
    renderScopeTree();
  });
  scopeSelectAllBtn?.addEventListener("click", () => {
    draftScopeMode = "selected";
    draftScopeIds = new Set(scopeDocsCache.map(d => d.id));
    renderScopeTree();
  });
  scopeClearAllBtn?.addEventListener("click", () => {
    draftScopeMode = "selected";
    draftScopeIds = new Set();
    renderScopeTree();
  });
  scopeCancelBtn?.addEventListener("click", () => {
    draftScopeMode = appliedScopeMode;
    draftScopeIds = new Set(appliedScopeIds);
    closeScopePopover();
    scopeToggleBtn?.focus();
  });
  scopeApplyBtn?.addEventListener("click", async () => {
    // Serialize writes from this page. Ignoring stale responses cannot undo
    // a late PUT that overwrites the newer selection on the server.
    if (scopeSavePending) return;
    scopeSavePending = Boolean(activeConvId);
    const prevMode = appliedScopeMode;
    const prevIds = new Set(appliedScopeIds);
    const prevMissing = missingDocsCount;
    const prevChanged = scopeChangedSinceLastQuestion;
    const prevSorted = Array.from(prevIds).sort((a, b) => a - b).join(",");

    const nextMode = draftScopeMode;
    const nextIds = new Set(draftScopeIds);
    const nextSorted = Array.from(nextIds).sort((a, b) => a - b).join(",");
    const scopeDidChange = prevMode !== nextMode || (nextMode === "selected" && prevSorted !== nextSorted);

    appliedScopeMode = nextMode;
    appliedScopeIds = nextIds;
    missingDocsCount = 0;
    if (scopeDidChange) {
      scopeChangedSinceLastQuestion = true;
    }
    invalidatePendingPreview();
    updateScopeTriggerAndButtons();
    closeScopePopover();
    if (activeConvId) {
      try {
        await requestData(`/api/conversations/${activeConvId}/scope`, {
          method: "PUT",
          headers: headers(true),
          body: JSON.stringify({
            scope_mode: nextMode,
            document_ids: nextMode === "selected" ? Array.from(nextIds) : null,
          }),
        });
      } catch (err) {
        appliedScopeMode = prevMode;
        appliedScopeIds = prevIds;
        missingDocsCount = prevMissing;
        scopeChangedSinceLastQuestion = prevChanged;
        showGlobalError(err.message || "Failed to save document selection. Previous selection restored.");
      } finally {
        scopeSavePending = false;
        updateScopeTriggerAndButtons();
      }
    }
  });

  // Initial load of folders and trigger button state
  refreshFolders();
  updateScopeTriggerAndButtons();

  const byId = id => document.getElementById(id);
  document.querySelectorAll(".browse").forEach(form => {
    const field = form.querySelector("input[type=search]");
    form.querySelector(".clear-filter")?.addEventListener("click", () => {
      field.value = "";
      form.requestSubmit();
    });
    form.addEventListener("submit", () => {
      form.querySelector(".pager span").textContent = "Loading…";
    });
  });

  async function requestData(url, options) {
    const response = await apiFetch(url, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Request failed.");
    return data;
  }

  function bindRename(button) {
    button.addEventListener("click", async () => {
      const title = prompt("Conversation title", button.previousElementSibling.textContent);
      if (title === null) return;
      try {
        await requestData("/api/conversations/" + button.dataset.id, {
          method: "PATCH", headers: headers(true), body: JSON.stringify({title}),
        });
        window.location.reload();
      } catch (error) { showGlobalError(error.message); }
    });
  }
  document.querySelectorAll(".rename").forEach(bindRename);

  const inspection = byId("inspection");
  let inspectionId;
  let inspectionPage;
  let inspectionEpoch = 0;
  async function inspect(page) {
    const epoch = ++inspectionEpoch;
    const body = byId("file-text");
    byId("purge").disabled = byId("file-prev").disabled = byId("file-next").disabled = true;
    byId("file-meta").textContent = "";
    byId("file-title").textContent = "Document";
    body.textContent = "Loading…";
    if (!inspection.open) inspection.showModal();
    try {
      const data = await requestData("/api/documents/" + inspectionId + "?page=" + page);
      if (epoch !== inspectionEpoch || !inspection.open) return;
      inspectionPage = page;
      byId("purge").disabled = false;
      const doc = data.document;
      byId("file-title").textContent = doc.title + " · #" + doc.id;
      byId("file-meta").textContent = [doc.original_name, doc.byte_size + " bytes",
        doc.created_at, doc.chunk_count + " chunks", "Page " + page].join(" · ");
      body.textContent = data.text;
      body.scrollTop = 0;
      byId("file-prev").disabled = page === 1;
      byId("file-next").disabled = !data.has_more;
    } catch (error) {
      if (epoch === inspectionEpoch) body.textContent = error.message;
    }
  }
  document.querySelectorAll(".inspect").forEach(button => {
    button.addEventListener("click", () => {
      inspectionId = button.dataset.id;
      inspect(1);
    });
  });
  byId("file-prev").addEventListener("click", () => inspect(inspectionPage - 1));
  byId("file-next").addEventListener("click", () => inspect(inspectionPage + 1));

  messagesContainer.scrollTop = messagesContainer.scrollHeight;
  byId("latest").addEventListener("click", () => {
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
  });
  messagesContainer.addEventListener("click", async event => {
    const button = event.target.closest(".copy");
    if (!button) return;
    try {
      await navigator.clipboard.writeText(button.closest("article").querySelector(".message-body").textContent);
      button.textContent = "Copied";
      setTimeout(() => { button.textContent = "Copy"; }, 1500);
    } catch {
      showGlobalError("Clipboard unavailable. Select and copy the text manually.");
    }
  });
  const older = byId("older");
  older?.addEventListener("click", async () => {
    if (older.disabled) return;
    older.disabled = true;
    older.textContent = "Loading…";
    try {
      const data = await requestData("/api/conversations/" + activeConvId + "?before=" + older.dataset.before);
      const fragment = document.createDocumentFragment();
      for (const msg of data.messages) appendMessage(fragment, msg);
      const notice = older.parentElement;
      const anchor = notice.nextElementSibling;
      const top = anchor.getBoundingClientRect().top;
      notice.after(fragment);
      if (!data.omitted_messages) notice.remove();
      else {
        older.dataset.before = data.messages[0].id;
        older.nextElementSibling.textContent = data.omitted_messages + " older messages";
      }
      messagesContainer.scrollTop += anchor.getBoundingClientRect().top - top;
    } catch (error) { showGlobalError(error.message); }
    finally {
      older.disabled = false;
      older.textContent = "Load older messages";
    }
  });

  const newConvBtn = document.getElementById("new-conv-btn");
  if (newConvBtn) {
    newConvBtn.addEventListener("click", async () => {
      if (newConvBtn.disabled) return;
      newConvBtn.disabled = true;
      invalidatePendingPreview();
      showGlobalError("");
      try {
        const resp = await apiFetch("/api/conversations", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify({ title: "New conversation" }),
        });
        const data = await resp.json();
        if (!resp.ok) {
          newConvBtn.disabled = false;
          showGlobalError(data.error || "Could not create conversation.");
          return;
        }
        window.location.href = `/?conversation_id=${encodeURIComponent(data.conversation.id)}`;
      } catch (_err) {
        newConvBtn.disabled = false;
        showGlobalError("Network error while creating conversation.");
      }
    });
  }

  function bindChatDelete(btn) {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.convId;
      if (!confirm("Delete this conversation?")) return;
      invalidatePendingPreview();
      try {
        const resp = await apiFetch(`/api/conversations/${encodeURIComponent(id)}`, {
          method: "DELETE",
          headers: headers(false),
        });
        if (!resp.ok) {
          const data = await resp.json();
          showGlobalError(data.error || "Failed to delete conversation.");
          return;
        }
        if (Number(id) === activeConvId) window.location.href = "/";
        else window.location.reload();
      } catch (_err) {
        showGlobalError("Network error while deleting conversation.");
      }
    });
  }
  document.querySelectorAll(".delete-conv-btn").forEach(bindChatDelete);

  const uploadForm = document.getElementById("upload-form");
  if (uploadForm) {
    uploadForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fileInput = document.getElementById("doc-file");
      const status = document.getElementById("upload-status");
      const btn = document.getElementById("upload-btn");
      if (!fileInput.files || fileInput.files.length === 0) return;

      invalidatePendingPreview();
      btn.disabled = true;
      status.className = "status-msg";
      status.textContent = "Uploading...";
      const formData = new FormData();
      formData.append("file", fileInput.files[0]);
      if (uploadFolderInput && uploadFolderInput.value) {
        formData.append("folder_id", uploadFolderInput.value);
      }

      try {
        const resp = await apiFetch("/api/documents", {
          method: "POST",
          headers: headers(false),
          body: formData,
        });
        const data = await resp.json();
        if (!resp.ok) {
          status.className = "status-msg err";
          status.textContent = data.error || "Upload failed.";
          return;
        }
        status.className = "status-msg ok";
        status.textContent = `Uploaded "${data.document.title}" (${data.document.chunk_count} chunks).`;
        window.location.reload();
      } catch (_err) {
        status.className = "status-msg err";
        status.textContent = "Network error during upload.";
      } finally {
        btn.disabled = false;
      }
    });
  }

  async function removeDocument(id, purge) {
    const notice = purge
      ? "Delete document #" + id + " and remove all linked source cards (excerpts and metadata) across conversations? Questions and generated answers remain. This cannot guarantee forensic erasure."
      : "Delete document #" + id + " and remove it from the search index? Previously saved conversation excerpts and generated answers may remain in history. To remove linked excerpts too, cancel and open the document title.";
    if (!confirm(notice)) return;
    invalidatePendingPreview();
    try {
      await requestData("/api/documents/" + id, {
        method: "DELETE", headers: headers(true),
        body: JSON.stringify({purge_excerpts: purge, confirmed: purge}),
      });
      window.location.reload();
    } catch (error) {
      if (inspection.open) inspection.close();
      showGlobalError(error.message);
    }
  }
  document.querySelectorAll(".delete-doc-btn").forEach(btn => {
    btn.addEventListener("click", () => removeDocument(btn.dataset.docId, false));
  });
  byId("purge").addEventListener("click", () => removeDocument(inspectionId, true));

  const pendingBar = document.getElementById("pending-action-bar");
  const pendingSummary = document.getElementById("pending-summary");
  const previewDialog = document.getElementById("preview-dialog");
  const previewBody = document.getElementById("preview-body");
  const previewNote = document.getElementById("preview-privacy-note");
  const previewCancel = document.getElementById("preview-cancel-btn");
  const previewConfirm = document.getElementById("preview-confirm-btn");

  const questionForm = document.getElementById("question-form");
  const questionInput = document.getElementById("question-input");
  const sendBtn = document.getElementById("send-btn");

  if (questionForm) {
    questionForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (searchInFlight || scopeSavePending) return;
      if (isEmptySelection(appliedScopeMode, appliedScopeIds)) {
        showGlobalError("Select at least one document before searching.");
        return;
      }
      const question = questionInput.value.trim();
      if (!question) return;

      invalidatePendingPreview();
      showGlobalError("");
      const searchEpoch = stateEpoch;
      searchInFlight = true;
      sendBtn.disabled = true;
      sendBtn.textContent = "Searching...";

      const payload = {
        question,
        conversation_id: activeConvId,
        follow_up: Boolean(byId("follow-up").checked),
        scope_mode: appliedScopeMode,
      };
      if (appliedScopeMode === "selected") {
        payload.document_ids = Array.from(appliedScopeIds);
      }

      try {
        const resp = await apiFetch("/api/search", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (searchEpoch !== stateEpoch) return;
        if (!resp.ok) {
          showGlobalError(data.error || "Search failed.");
          return;
        }

        if (data.conversation) {
          const firstChat = !activeConvId;
          activeConvId = data.conversation.id;
          if (window.history) {
            const address = new URL(window.location.href);
            address.searchParams.set("conversation_id", activeConvId);
            window.history.replaceState(null, "", address);
            const link = document.querySelector(".nav-item.active a");
            if (link) link.textContent = data.conversation.title;
            if (firstChat) {
              const row = makeEl("li", "nav-item active");
              const chat = makeEl("a", "nav-link", data.conversation.title);
              chat.href = address.href;
              row.appendChild(chat);
              const rename = makeEl("button", "icon-btn rename", "Edit");
              rename.dataset.id = activeConvId;
              bindRename(rename);
              row.appendChild(rename);
              const remove = makeEl("button", "icon-btn delete-conv-btn", "×");
              remove.dataset.convId = activeConvId;
              remove.setAttribute("aria-label", "Delete conversation");
              bindChatDelete(remove);
              row.appendChild(remove);
              byId("chat-page").textContent = "1 found · 1/1";
              byId("conv-list").replaceChildren(row);
              byId("chat-count").textContent = "1";
              document.querySelectorAll(".browse").forEach(form => {
                const hidden = makeEl("input");
                hidden.type = "hidden";
                hidden.name = "conversation_id";
                hidden.value = activeConvId;
                form.appendChild(hidden);
              });
            }
          }
          messagesContainer.dataset.convId = String(activeConvId);
          const titleEl = document.getElementById("active-conv-title");
          if (titleEl) titleEl.textContent = data.conversation.title;
        }

        appendMessage(messagesContainer, { role: "user", mode: "question", content: question });
        appendMessage(messagesContainer, {
          role: "assistant",
          mode: "offline_search",
          content: data.content,
          sources: data.sources,
        });

        if (data.scope_hash) {
          lastQuestionScopeKey = data.scope_hash;
          currentScopeKey = data.scope_hash;
          scopeChangedSinceLastQuestion = false;
        }
        byId("follow-up").checked = false;
        updateFollowUpEligibility();
        if (questionInput.value.trim() === question) questionInput.value = "";

        if (data.sources && data.sources.length > 0) {
          pendingInference = {
            question,
            previous_id: data.previous_id,
            conversation_id: activeConvId,
            provider: activeProvider,
            chunk_ids: data.sources.map((s) => s.chunk_id),
            scope_mode: appliedScopeMode,
            document_ids: appliedScopeMode === "selected" ? Array.from(appliedScopeIds) : null,
          };
          pendingSummary.textContent = `Optional: generate an AI answer using ${data.sources.length} retrieved excerpt(s) with provider "${activeProvider}".`;
          if (previewBtn) previewBtn.disabled = false;
          if (data.previous_id) pendingSummary.textContent += " Includes the previous question.";
          pendingBar.classList.remove("hidden");
        } else {
          pendingInference = null;
          pendingSummary.textContent = "No supporting excerpts retrieved. AI generation disabled.";
          if (previewBtn) previewBtn.disabled = true;
          pendingBar.classList.remove("hidden");
        }
      } catch (_err) {
        if (searchEpoch === stateEpoch) showGlobalError("Network error during search.");
      } finally {
        searchInFlight = false;
        updateScopeTriggerAndButtons();
        sendBtn.textContent = "Search";
      }
    });
  }

  function makeRequestId() {
    if (window.crypto && window.crypto.randomUUID) return window.crypto.randomUUID();
    return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  }

  if (previewBtn && previewDialog) {
    previewBtn.addEventListener("click", async () => {
      if (!pendingInference || !pendingInference.chunk_ids || pendingInference.chunk_ids.length === 0) {
        showGlobalError("No supporting excerpts found for query.");
        return;
      }
      showGlobalError("");
      previewBtn.disabled = true;
      if (activePreviewController) {
        activePreviewController.abort();
      }
      activePreviewController = new AbortController();
      const reqId = ++activePreviewRequestId;

      try {
        const resp = await apiFetch("/api/inference/preview", {
          method: "POST",
          headers: headers(true),
          signal: activePreviewController.signal,
          body: JSON.stringify(pendingInference),
        });
        const data = await resp.json();
        if (activePreviewRequestId !== reqId) return;
        if (!resp.ok) {
          showGlobalError(data.error || "Cannot preview inference request.");
          return;
        }
        const p = data.preview;
        if (!p.excerpts || p.excerpts.length === 0) {
          showGlobalError("No supporting excerpts found for query.");
          return;
        }
        const contribNote = (typeof p.contributing_document_count === "number" && typeof p.selected_document_count === "number")
          ? `${p.contributing_document_count} of ${p.selected_document_count} selected document(s) contributed ${p.excerpts.length} excerpt(s)`
          : `${p.excerpts.length} excerpt(s)`;
        previewNote.textContent = p.is_external
          ? `EXTERNAL TRANSMISSION WARNING: ${contribNote} (${p.evidence_char_count} chars) will be sent to ${p.provider_display_name} (${p.model}). Only these excerpts are transmitted, not full documents. Do not send private or confidential data.`
          : `Local provider "${p.provider_display_name}" (${p.model}) — ${contribNote}. No external network call will be made.`;

        const lines = [`Question:\n${p.question}`, ""];
        if (p.previous) lines.unshift("Previous question included:", p.previous, "");
        if (p.weak_evidence) lines.unshift("Limited keyword overlap. Review relevance before confirming.", "");
        if (p.dropped_sources > 0) {
          lines.push(`(${p.dropped_sources} previously selected excerpt(s) were deleted and excluded.)\n`);
        }
        if (p.system_instruction) lines.push("System instructions:", p.system_instruction, "");
        if (p.max_output_tokens) lines.push("Output token limit: " + p.max_output_tokens, "");
        lines.push(p.is_external ? "Excerpts to transmit:" : "Local excerpts:");
        for (const ex of p.excerpts) {
          lines.push(`\n[${ex.source_label}]\n${ex.excerpt}`);
        }
        previewBody.textContent = lines.join("\n");
        previewConfirm.dataset.previewId = p.preview_id || "";
        previewConfirm.dataset.requestId = makeRequestId();
        previewDialog.showModal();
      } catch (err) {
        if (activePreviewRequestId !== reqId || (err && err.name === "AbortError")) return;
        showGlobalError("Network error while building preview.");
      } finally {
        if (activePreviewRequestId === reqId) {
          previewBtn.disabled = false;
        }
      }
    });

    previewDialog.addEventListener("cancel", (e) => {
      if (inferInFlight) {
        e.preventDefault();
        return;
      }
      previewConfirm.dataset.previewId = "";
    });

    previewCancel.addEventListener("click", () => {
      if (inferInFlight) return;
      previewConfirm.dataset.previewId = "";
      previewDialog.close();
    });

    previewConfirm.addEventListener("click", async () => {
      if (!pendingInference || !pendingInference.chunk_ids || pendingInference.chunk_ids.length === 0 || inferInFlight) return;
      const previewId = previewConfirm.dataset.previewId || "";
      if (!previewId) {
        showGlobalError("Preview has expired or is missing. Please preview again.");
        previewDialog.close();
        return;
      }
      const reqEpoch = ++stateEpoch;
      inferInFlight = true;
      previewConfirm.disabled = true;
      previewConfirm.textContent = "Generating...";
      if (previewCancel) previewCancel.disabled = true;
      showGlobalError("");

      const payload = {
        preview_id: previewId,
        provider: pendingInference.provider,
        confirmed: true,
        request_id: previewConfirm.dataset.requestId || makeRequestId(),
      };

      try {
        const resp = await apiFetch("/api/inference/confirm", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (stateEpoch !== reqEpoch) return;
        previewDialog.close();
        previewConfirm.dataset.previewId = "";
        if (!resp.ok) {
          showGlobalError(data.error || "Inference request failed.");
          if (data.message_id) appendMessage(messagesContainer, {
            role: "assistant",
            mode: "error",
            content: data.error || "Inference request failed.",
          });
          return;
        }
        appendMessage(messagesContainer, {
          role: "assistant",
          mode: "ai_answer",
          content: data.content,
          provider: data.provider,
          model: data.model,
          sources: data.sources,
        });
        pendingBar.classList.add("hidden");
        pendingInference = null;
      } catch (_err) {
        if (stateEpoch !== reqEpoch) return;
        previewDialog.close();
        previewConfirm.dataset.previewId = "";
        showGlobalError("Network error during inference request.");
      } finally {
        inferInFlight = false;
        previewConfirm.disabled = false;
        previewConfirm.textContent = "Confirm & Generate";
        if (previewCancel) previewCancel.disabled = false;
      }
    });
  }
})();
