(() => {
  const camera = document.querySelector("[data-rental-camera]");
  if (!camera) return;

  const form = camera.closest("form");
  const gallery = form.querySelector('input[name="images"]');
  const previews = camera.querySelector("[data-camera-previews]");
  const status = camera.querySelector("[data-camera-status]");
  const input = camera.querySelector("[data-camera-input]");
  const maxImages = Number(input.dataset.maxImages);
  const maxBytes = Number(input.dataset.maxBytes);
  const limitMessage = "拍照與選取的圖片合計最多 " + maxImages + " 張。";
  let photoNumber = 0;

  const updateStatus = () => {
    const count = previews.childElementCount;
    status.textContent = count ? "已拍攝 " + count + " 張照片。" : "";
  };

  camera.addEventListener("change", (event) => {
    const photographed = event.target;
    if (!photographed.matches("[data-camera-input]") || !photographed.files.length) return;
    const photo = photographed.files[0];
    const count = previews.childElementCount + gallery.files.length;
    if (count >= maxImages || photo.size > maxBytes) {
      photographed.value = "";
      status.textContent = count >= maxImages ? limitMessage : "每張圖片不可超過 5 MB。";
      return;
    }

    // Keep the populated control for submission and give the next shot a fresh control.
    const nextInput = photographed.cloneNode();
    nextInput.value = "";
    photographed.removeAttribute("id");
    photographed.removeAttribute("data-camera-input");
    photographed.hidden = true;
    photographed.after(nextInput);

    const preview = document.createElement("div");
    preview.className = "asset-image-item";
    const image = document.createElement("img");
    const url = URL.createObjectURL(photo);
    image.alt = "新拍照片 " + ++photoNumber;
    image.addEventListener("load", () => URL.revokeObjectURL(url), {once: true});
    image.addEventListener("error", () => URL.revokeObjectURL(url), {once: true});
    image.src = url;

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "btn ghost";
    remove.textContent = "移除";
    remove.setAttribute("aria-label", "移除" + image.alt);
    remove.addEventListener("click", () => {
      URL.revokeObjectURL(url);
      photographed.remove();
      preview.remove();
      updateStatus();
      camera.querySelector("[data-camera-input]").focus();
    });
    preview.append(image, remove);
    previews.append(preview);
    updateStatus();
  });

  form.addEventListener("submit", (event) => {
    if (previews.childElementCount + gallery.files.length <= maxImages) return;
    event.preventDefault();
    status.textContent = limitMessage;
    camera.querySelector("[data-camera-input]").focus();
  });
})();
