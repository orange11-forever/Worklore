const button = document.querySelector("#sign-out");
const error = document.querySelector("#session-error");
const token = document.querySelector('meta[name="csrf-token"]').content;

button.addEventListener("click", async () => {
    button.disabled = true;
    error.hidden = true;
    try {
        const response = await fetch("/session", {
            method: "DELETE",
            headers: { "X-CSRF-Token": token },
        });
        if (response.status !== 204 && response.status !== 401) {
            throw new Error("Logout failed");
        }
        window.location.replace("/");
    } catch {
        error.textContent = "退出失败，请刷新后重试。";
        error.hidden = false;
        button.disabled = false;
    }
});
