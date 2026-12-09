(() => {
  const bindNumberLines = (input) => {
    if (input.dataset.numberLinesBound) return;
    input.dataset.numberLinesBound = "true";
    const group = input.closest("[data-asset-number-group]");
    const countError = group.querySelector("[data-asset-number-count-error]");
    const quantityInput = input.form.elements.quantity;
    const updateCount = () => {
      const quantity = Number(quantityInput?.value ?? group.dataset.numberQuantity);
      const count = input.value.split(/\r\n?|\n/).filter((line) => line.trim()).length;
      const message = Number.isInteger(quantity) && quantity > 0 && count !== quantity
        ? `財產數量為 ${quantity} 件，已填寫 ${count} 組財產編號。每件財產需有一組編號。` : "";
      input.setCustomValidity(message);
      countError.textContent = message;
      countError.hidden = !message;
    };
    input.addEventListener("input", updateCount);
    quantityInput?.addEventListener("input", updateCount);
    updateCount();

    const suggestionUrl = input.form.dataset.numberSuggestionUrl;
    if (!suggestionUrl) return;
    const warning = group.querySelector("[data-number-suggestion-warning]");
    const fields = ["company", "department", "category", "purchase_date", "quantity"];
    let manuallyEdited = input.form.hasAttribute("data-number-form-bound");
    let request;
    const updateWarning = (message) => {
      warning.textContent = message;
      warning.hidden = !message;
    };
    const refreshSuggestion = async () => {
      if (manuallyEdited) return;
      request?.abort();
      input.value = "";
      updateCount();
      updateWarning("");
      const url = new URL(suggestionUrl, window.location.origin);
      for (const field of fields) {
        const value = input.form.elements[field].value;
        if (!value) return;
        url.searchParams.set(field, value);
      }
      const quantity = Number(quantityInput.value);
      if (!Number.isInteger(quantity) || quantity < 1) return;
      request = new AbortController();
      const {signal} = request;
      try {
        const response = await fetch(url, {signal});
        if (!response.ok) throw new Error("number suggestion failed");
        const result = await response.json();
        if (signal.aborted) return;
        input.value = result.asset_numbers.join("\n");
        updateCount();
        if (result.asset_numbers.length < quantity) {
          updateWarning(result.warning || "請手動補齊每件財產的編號。");
        }
      } catch {
        if (!signal.aborted) updateWarning("暫時無法取得建議編號，請手動輸入。");
      }
    };
    fields.forEach((field) => input.form.elements[field].addEventListener("change", refreshSuggestion));
    input.addEventListener("input", () => {
      manuallyEdited = Boolean(input.value.trim());
      request?.abort();
    });
  };

  const bindAssetForm = (root = document) => {
    root.querySelectorAll("[data-asset-number-lines]").forEach(bindNumberLines);
    const assetForm = root.querySelector("[data-asset-form]");
    const unitPriceInput = assetForm?.querySelector("[data-asset-unit-price]");
    const businessTaxInput = assetForm?.querySelector("[data-asset-business-tax]");
    const totalInput = assetForm?.querySelector("[data-asset-total]");
    if (unitPriceInput && businessTaxInput && totalInput && !totalInput.dataset.totalBound) {
      totalInput.dataset.totalBound = "true";
      const quantityInput = totalInput.hasAttribute("data-total-by-quantity") ? assetForm.elements.quantity : null;
      const amountInCents = (value) => {
        const cents = Math.round(Number(value) * 100);
        return Number.isSafeInteger(cents) && cents >= 0 ? BigInt(cents) : 0n;
      };
      const updateTotal = () => {
        const quantity = quantityInput ? Number(quantityInput.value) : 1;
        if (!Number.isSafeInteger(quantity) || quantity < 1) {
          totalInput.value = "";
          return;
        }
        const total = (amountInCents(unitPriceInput.value) + amountInCents(businessTaxInput.value)) * BigInt(quantity);
        totalInput.value = `${total / 100n}.${String(total % 100n).padStart(2, "0")}`;
      };
      unitPriceInput.addEventListener("input", updateTotal);
      businessTaxInput.addEventListener("input", updateTotal);
      quantityInput?.addEventListener("input", updateTotal);
      updateTotal();
    }
    const imageInput = assetForm?.querySelector('input[name="images"]');
    const preview = assetForm?.querySelector("[data-image-preview]");
    if (imageInput && preview && !imageInput.dataset.previewBound) {
      imageInput.dataset.previewBound = "true";
      let previewUrls = [];
      imageInput.addEventListener("change", () => {
        previewUrls.forEach((url) => URL.revokeObjectURL(url));
        previewUrls = [];
        preview.replaceChildren();
        const files = Array.from(imageInput.files);
        const error = files.length > 10 ? "每次最多上傳 10 張圖片。" :
          files.some((file) => file.size > 5 * 1024 * 1024) ? "每張圖片不可超過 5 MB。" : "";
        imageInput.setCustomValidity(error);
        if (error) {
          preview.textContent = error;
          imageInput.reportValidity();
          return;
        }
        files.forEach((file) => {
          const item = document.createElement("figure");
          item.className = "asset-image-item";
          const img = document.createElement("img");
          img.src = URL.createObjectURL(file);
          img.addEventListener("load", () => URL.revokeObjectURL(img.src), {once: true});
          img.addEventListener("error", () => URL.revokeObjectURL(img.src), {once: true});
          previewUrls.push(img.src);
          img.alt = file.name;
          const caption = document.createElement("figcaption");
          caption.textContent = file.name;
          item.append(img, caption);
          preview.append(item);
        });
      });
    }
    if (!assetForm || assetForm.dataset.numberCheckBound) return;

    const numberInput = assetForm.querySelector("#id_asset_no");
    const numberStatus = assetForm.querySelector("[data-number-status]");
    const checkUrl = assetForm.dataset.numberCheckUrl;
    if (!numberInput || numberInput.disabled || !numberStatus || !checkUrl) return;

    assetForm.dataset.numberCheckBound = "true";
    let debounceTimer;
    let activeRequest;

    const updateStatus = (state, message) => {
      numberStatus.dataset.state = state;
      numberStatus.textContent = message;
    };

    const checkNumber = async () => {
      const assetNumber = numberInput.value.trim();
      activeRequest?.abort();
      numberInput.setCustomValidity("");

      if (!assetNumber || assetNumber.toUpperCase() === assetForm.dataset.currentAssetNumber?.toUpperCase()) {
        updateStatus("", "");
        return;
      }

      activeRequest = new AbortController();
      updateStatus("checking", "正在檢查編號…");

      try {
        const url = new URL(checkUrl, window.location.origin);
        url.searchParams.set("asset_no", assetNumber);
        const response = await fetch(url, {
          headers: { "X-Requested-With": "XMLHttpRequest" },
          signal: activeRequest.signal,
        });
        if (!response.ok) throw new Error("number check failed");

        const result = await response.json();
        if (result.exists) {
          const message = "此財產編號已存在，請使用其他編號。";
          numberInput.setCustomValidity(message);
          updateStatus("duplicate", message);
        } else {
          numberInput.setCustomValidity("");
          updateStatus("available", "此財產編號可以使用。");
        }
      } catch (error) {
        if (error.name === "AbortError") return;
        numberInput.setCustomValidity("");
        updateStatus("error", "暫時無法檢查，送出時會再次驗證。");
      }
    };

    numberInput.addEventListener("input", () => {
      activeRequest?.abort();
      window.clearTimeout(debounceTimer);
      numberInput.setCustomValidity("");
      updateStatus("checking", numberInput.value.trim() ? "等待檢查…" : "");
      debounceTimer = window.setTimeout(checkNumber, 350);
    });

    numberInput.addEventListener("blur", () => {
      window.clearTimeout(debounceTimer);
      checkNumber();
    });
  };

  window.bindAssetForm = bindAssetForm;
  bindAssetForm();
})();
