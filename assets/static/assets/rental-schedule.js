(() => {
  const form = document.querySelector("[data-rental-schedule-form]");
  if (!form?.requestSubmit || !window.fetch || !window.AbortController) return;

  const status = document.querySelector("[data-rental-schedule-status]");
  const submit = form.querySelector("[data-rental-schedule-submit]");
  const recordsForm = document.querySelector("[data-rental-records-form]");
  const recordLinks = document.querySelectorAll("[data-rental-records-link]");
  let results = document.querySelector("[data-rental-schedule-results]");
  let activeRequest;
  submit.hidden = true;

  function preserveRecordFilters(params) {
    if (recordsForm) {
      for (const field of ["equipment", "date"]) {
        const input = recordsForm.elements.namedItem(field);
        input.value = params.get(field);
        input.disabled = false;
      }
    }
    for (const link of recordLinks) {
      const url = new URL(link.href);
      url.searchParams.set("equipment", params.get("equipment"));
      url.searchParams.set("date", params.get("date"));
      link.href = url;
    }
  }

  form.addEventListener("change", (event) => {
    if (event.target.name !== "equipment" && event.target.name !== "date") return;
    activeRequest?.abort();
    if (form.checkValidity()) form.requestSubmit();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    activeRequest?.abort();
    const controller = new AbortController();
    activeRequest = controller;
    const url = new URL(form.action);
    url.search = new URLSearchParams(new FormData(form));
    url.hash = window.location.hash;
    results.setAttribute("aria-busy", "true");
    status.textContent = "正在更新租借時間總表。";
    try {
      const response = await fetch(url, {
        headers: {"X-Requested-With": "XMLHttpRequest"},
        signal: controller.signal,
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (!response.ok && response.status !== 422) throw new Error("Schedule request failed");
      const markup = new DOMParser().parseFromString(await response.text(), "text/html");
      if (controller.signal.aborted) return;
      const updated = markup.querySelector("[data-rental-schedule-results]");
      if (!updated) throw new Error("Missing schedule results");
      const previousGrid = results.querySelector(".rental-week-scroll");
      results.replaceWith(updated);
      results = updated;
      if (previousGrid) results.querySelector(".rental-week-scroll")?.scrollTo(previousGrid.scrollLeft, previousGrid.scrollTop);
      submit.hidden = true;
      if (response.ok) {
        form.querySelectorAll(".errorlist").forEach((list) => list.remove());
        form.querySelectorAll(".field.error").forEach((field) => field.classList.remove("error"));
        form.querySelectorAll("[aria-invalid]").forEach((field) => field.removeAttribute("aria-invalid"));
        history.replaceState(history.state, "", url);
        preserveRecordFilters(url.searchParams);
      }
      status.textContent = response.ok ? "租借時間總表已更新。" : "";
    } catch (error) {
      if (controller.signal.aborted) return;
      status.textContent = "無法更新租借時間總表，請重試。";
      submit.hidden = false;
    } finally {
      if (activeRequest === controller) {
        results.removeAttribute("aria-busy");
        if (controller.signal.aborted) status.textContent = "";
        activeRequest = undefined;
      }
    }
  });
})();
