const navigation = document.querySelector("[data-navigation]");

if (navigation) {
    const toggle = navigation.querySelector(".menu-toggle");
    const menu = navigation.querySelector(".nav");
    const account = navigation.querySelector(".account-menu");
    const compact = window.matchMedia("(max-width: 61rem)");

    function showMenu(open) {
        menu.hidden = compact.matches && !open;
        toggle.hidden = !compact.matches;
        toggle.setAttribute("aria-expanded", String(compact.matches && open));
    }

    showMenu(false);
    compact.addEventListener("change", () => showMenu(false));
    toggle.addEventListener("click", () => {
        account.open = false;
        showMenu(toggle.getAttribute("aria-expanded") === "false");
    });
    account.addEventListener("toggle", () => {
        if (account.open) showMenu(false);
    });
    document.addEventListener("click", event => {
        if (!account.contains(event.target)) account.open = false;
        if (!menu.contains(event.target) && !toggle.contains(event.target)) showMenu(false);
    });
    navigation.addEventListener("keydown", event => {
        if (event.key !== "Escape") return;
        if (account.open) {
            account.open = false;
            account.querySelector("summary").focus();
        } else if (toggle.getAttribute("aria-expanded") === "true") {
            showMenu(false);
            toggle.focus();
        }
    });
}

document.querySelectorAll(".file-picker").forEach(picker => {
    const input = picker.querySelector('input[type="file"]');
    const label = picker.querySelector(".file-picker-label");
    const name = picker.querySelector(".file-picker-name");

    function showFilename() {
        name.textContent = input.files[0]?.name ?? "Aucun fichier sélectionné";
        picker.classList.toggle("has-file", input.files.length > 0);
    }

    label.hidden = false;
    picker.classList.add("file-picker-ready");
    input.addEventListener("change", showFilename);
    window.addEventListener("pageshow", showFilename);
    showFilename();
});

document.querySelectorAll("form[data-pending]").forEach(form => {
    const button = form.querySelector('button[type="submit"]');
    const status = form.querySelector("[data-submit-status]");
    if (!button) return;

    form.addEventListener("submit", () => {
        button.disabled = true;
        button.classList.add("is-pending");
        if (status) status.textContent = form.dataset.pending;
    });
    window.addEventListener("pageshow", () => {
        if (!button.classList.contains("is-pending")) return;
        button.disabled = false;
        button.classList.remove("is-pending");
        if (status) status.textContent = "";
    });
});
