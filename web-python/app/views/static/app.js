function updateFilePicker(input) {
    const picker = input.closest(".file-picker");
    if (!picker) return;
    picker.querySelector(".file-picker-name").textContent = input.files[0]?.name ?? "Aucun fichier sélectionné";
    picker.classList.toggle("has-file", input.files.length > 0);
}

function updateExtractionFormat(form) {
    const profile = form.elements.profile.value;
    const file = form.elements.file;
    const workbook = profile === "bordereau";
    const accept = workbook ? form.dataset.board : profile === "texte" ? form.dataset.text : form.dataset.pdf;
    if (file.accept !== accept) {
        file.value = "";
        file.accept = accept;
        updateFilePicker(file);
    }
    form.querySelector("#pdf-format").hidden = workbook || profile === "texte";
    form.querySelector("#text-formats").hidden = profile !== "texte";
    form.querySelector("#board-format").hidden = !workbook;
    form.querySelector("#strict-ocr").hidden = workbook;
    form.elements.glm_only.disabled = workbook;
}

function prepareView(scope) {
    for (const picker of scope.querySelectorAll(".file-picker")) {
        picker.querySelector(".file-picker-label").hidden = false;
        picker.classList.add("file-picker-ready");
        updateFilePicker(picker.querySelector('input[type="file"]'));
    }
    const extraction = scope.querySelector("[data-extraction-form]");
    if (extraction) updateExtractionFormat(extraction);
}

document.addEventListener("change", event => {
    const input = event.target;
    if (input.matches('input[type="file"]')) updateFilePicker(input);
    if (input.name === "profile" && input.form?.matches("[data-extraction-form]")) {
        updateExtractionFormat(input.form);
    }
});

function revealAnchor(url) {
    if (!url.hash) return false;
    const id = url.hash.slice(1);
    const target = document.getElementById(id);
    if (!target) return false;
    for (let section = target.closest("details"); section; section = section.parentElement.closest("details")) {
        section.open = true;
    }
    target.scrollIntoView({block: "start"});
    if (!target.matches("details")) target.focus({preventScroll: true});
    else target.querySelector("summary")?.focus({preventScroll: true});
    return true;
}

function localPage(url) {
    return url.origin === location.origin && /^\/(?:dashboard|marches|decomptes|tests\/extraction|settings)(?:\/|$)/.test(url.pathname)
        && !url.pathname.endsWith("/original");
}

function workspaceNavigation(workspace) {
    const content = workspace.querySelector("#main-content");
    const sidebar = workspace.querySelector(".workspace-sidebar");
    const navigation = workspace.querySelector("#workspace-nav");
    const account = workspace.querySelector(".account-menu");
    const toggle = workspace.querySelector(".menu-toggle");
    const status = workspace.querySelector("#workspace-status");
    const compact = window.matchMedia("(max-width: 61rem)");
    let renderedUrl = new URL(location.href);
    let activeRead;
    let saving = false;

    function showMenu(open) {
        sidebar.hidden = compact.matches && !open;
        toggle.hidden = !compact.matches;
        toggle.setAttribute("aria-expanded", String(compact.matches && open));
    }

    function setStatus(message, failed = false) {
        status.textContent = message;
        status.toggleAttribute("data-error", failed);
    }

    function sameView(url) {
        return url.pathname === renderedUrl.pathname && url.search === renderedUrl.search;
    }

    async function navigate(url, {method = "GET", body, pending = "Chargement…", fromHistory = false, scroll} = {}) {
        const writing = method === "POST";
        const controller = new AbortController();
        if (saving && !fromHistory) return;
        activeRead?.abort();
        if (writing) saving = true;
        else activeRead = controller;
        const startingUrl = location.href;
        setStatus(pending);
        content.setAttribute("aria-busy", "true");
        try {
            const response = await fetch(url, {method, body, signal: controller.signal, credentials: "same-origin", cache: "no-store"});
            if (writing && location.href !== startingUrl) return;
            const page = new DOMParser().parseFromString(await response.text(), "text/html");
            const nextContent = page.querySelector("[data-workspace] #main-content");
            if (!nextContent) {
                if (!writing || response.redirected) location.assign(response.url || url.href);
                else setStatus("Le serveur n’a pas pu traiter la demande.", true);
                return;
            }
            const destination = new URL(response.url || url.href);
            if (destination.pathname === url.pathname) destination.hash = url.hash;
            if (writing && !response.redirected) destination.href = location.href;
            if (!fromHistory && destination.href !== location.href) {
                history.replaceState({scroll: window.scrollY}, "");
                history.pushState({scroll: 0}, "", destination);
            }
            document.title = page.title;
            document.documentElement.dataset.theme = page.documentElement.dataset.theme;
            navigation.replaceChildren(...page.querySelector("#workspace-nav").childNodes);
            account.replaceChildren(...page.querySelector(".account-menu").childNodes);
            account.open = false;
            showMenu(false);
            content.replaceChildren(...nextContent.childNodes);
            renderedUrl = destination;
            prepareView(content);
            content.focus({preventScroll: true});
            if (scroll != null) window.scrollTo(0, scroll);
            else if (!revealAnchor(destination)) window.scrollTo(0, 0);
            setStatus("");
        } catch (error) {
            if (error.name !== "AbortError") {
                if (fromHistory) location.reload();
                else setStatus("La demande a été interrompue. Vérifiez le dossier avant de réessayer.", true);
            }
        } finally {
            if (writing) saving = false;
            else if (activeRead === controller) activeRead = undefined;
            if (!activeRead && !saving) content.removeAttribute("aria-busy");
        }
    }

    showMenu(false);
    compact.addEventListener("change", () => showMenu(false));
    toggle.addEventListener("click", () => {
        account.open = false;
        showMenu(toggle.getAttribute("aria-expanded") === "false");
    });
    account.addEventListener("toggle", () => { if (account.open) showMenu(false); });
    workspace.addEventListener("click", event => {
        if (!account.contains(event.target)) account.open = false;
        if (!sidebar.contains(event.target) && !toggle.contains(event.target)) showMenu(false);
        const link = event.target.closest("a[href]");
        if (!link || link.target || link.hasAttribute("download") || event.defaultPrevented || event.button !== 0
            || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        const url = new URL(link.href);
        if (!localPage(url)) return;
        event.preventDefault();
        if (saving) return;
        const menu = link.closest(".actions-menu");
        if (menu) menu.open = false;
        if (sameView(url) && url.hash
            && !link.hasAttribute("data-refresh") && document.getElementById(url.hash.slice(1))) {
            activeRead?.abort();
            if (url.href !== location.href) {
                history.replaceState({scroll: window.scrollY}, "");
                history.pushState({scroll: 0}, "", url);
            }
            setStatus("");
            revealAnchor(url);
            return;
        }
        navigate(url);
    });
    workspace.addEventListener("keydown", event => {
        if (event.key !== "Escape") return;
        const opened = event.target.closest("details[open]");
        if (opened?.matches(".account-menu, .actions-menu")) {
            opened.open = false;
            opened.querySelector("summary").focus();
        } else if (toggle.getAttribute("aria-expanded") === "true") {
            showMenu(false);
            toggle.focus();
        }
    });
    workspace.addEventListener("submit", event => {
        const form = event.target;
        if (event.defaultPrevented || form.target) return;
        if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
            event.preventDefault();
            return;
        }
        const url = new URL(form.action);
        if (!localPage(url)) return;
        event.preventDefault();
        if (saving) return;
        const values = new FormData(form, event.submitter);
        const method = form.method.toUpperCase();
        let body;
        if (method === "GET") url.search = new URLSearchParams(values);
        else body = form.enctype === "multipart/form-data" ? values : new URLSearchParams(values);
        const button = event.submitter;
        if (button) button.disabled = true;
        navigate(url, {method, body, pending: form.dataset.pending}).finally(() => {
            if (button) button.disabled = false;
        });
    });
    history.scrollRestoration = "manual";
    window.addEventListener("popstate", event => {
        const url = new URL(location.href);
        if (!sameView(url)) {
            navigate(url, {fromHistory: true, scroll: event.state?.scroll});
            return;
        }
        activeRead?.abort();
        if (!saving) setStatus("");
        if (!revealAnchor(url)) window.scrollTo(0, event.state?.scroll ?? 0);
    });
    window.addEventListener("hashchange", () => revealAnchor(new URL(location.href)));
    revealAnchor(new URL(location.href));
}

prepareView(document);
const workspace = document.querySelector("[data-workspace]");
if (workspace) workspaceNavigation(workspace);
