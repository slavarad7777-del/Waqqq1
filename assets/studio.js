/* The detail view shares the overview's selection and keeps full JPEGs local. */
function openStudio(index, frames, onReturn, onSelection) {
  const panel = document.querySelector("#detail-template").content.firstElementChild.cloneNode(true);
  const control = name => panel.querySelector("[data-control=" + name + "]");
  const strip = control("strip");
  const track = strip.firstElementChild;
  const time = control("time");
  const counter = control("counter");
  const compare = control("compare");
  const back = control("back");
  back.disabled = true;
  const select = control("select");
  const save = control("save");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const gallery = new PhotoSwipe({
    index, loop: false, bgOpacity: 1, mainClass: "studio-view",
    dataSource: frames.map(entry => ({
      src: entry.fullUrl, msrc: entry.thumb, width: entry.width, height: entry.height,
      element: entry.button, thumbCropped: true, alt: entry.label
    })),
    initialZoomLevel: level => Math.min(2, level.panAreaSize.x / level.elementSize.x, level.panAreaSize.y / level.elementSize.y),
    secondaryZoomLevel: level => Math.min(4, level.initial * 2.5),
    close: false, counter: false, zoom: false, arrowPrev: false, arrowNext: false,
    paddingFn: size => ({top: 54, bottom: size.y < 460 ? 94 : 152, left: 0, right: 0}),
    returnFocus: false, showAnimationDuration: reduced ? 0 : 240, hideAnimationDuration: reduced ? 0 : 210,
    imageClickAction: "toggle-controls", tapAction: "toggle-controls", doubleTapAction: "zoom"
  });

  const fragment = document.createDocumentFragment();
  for (const [i, frame] of frames.entries()) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "strip-frame";
    button.setAttribute("aria-label", frame.label);
    const image = new Image();
    image.src = frame.thumb;
    image.alt = "";
    image.loading = "lazy";
    button.append(image);
    button.onclick = () => { stripDriving = false; gallery.goTo(i); };
    fragment.append(button);
  }
  track.append(fragment);
  let rail, stripDriving = false, previousLayer, compareHeld = false;
  function endCompare() {
    previousLayer?.remove();
    previousLayer = undefined;
    compareHeld = false;
    compare.setAttribute("aria-pressed", "false");
    time.textContent = frames[gallery.currIndex].timecode;
  }
  function beginCompare() {
    const slide = gallery.currSlide;
    if (compareHeld || !slide || slide.index === 0 || !slide.content.element) return;
    compareHeld = true;
    compare.setAttribute("aria-pressed", "true");
    const previous = frames[slide.index - 1];
    const image = new Image();
    image.className = "pswp__img compare-image";
    image.alt = previous.label;
    image.src = previous.fullUrl;
    previousLayer = image;
    const reveal = () => {
      if (previousLayer !== image || !compareHeld) return;
      image.style.width = slide.content.element.style.width;
      image.style.height = slide.content.element.style.height;
      slide.container.append(image);
      time.textContent = previous.timecode;
    };
    if (image.complete && image.naturalWidth) reveal();
    else image.onload = reveal;
  }
  compare.onpointerdown = e => {
    if (e.button !== 0) return;
    e.preventDefault();
    compare.setPointerCapture(e.pointerId);
    beginCompare();
  };
  compare.onpointerup = compare.onpointercancel = compare.onlostpointercapture = endCompare;
  compare.oncontextmenu = event => event.preventDefault();
  compare.onkeydown = e => {
    if (e.key === " " || e.key === "Enter") { e.preventDefault(); beginCompare(); }
  };
  compare.onkeyup = e => { if (e.key === " " || e.key === "Enter") endCompare(); };
  compare.onblur = endCompare;
  back.onclick = () => gallery.close();
  gallery.on("openingAnimationEnd", () => { back.disabled = false; });
  function sync() {
    endCompare();
    const i = gallery.currIndex, frame = frames[i];
    counter.textContent = String(i + 1).padStart(2, "0") + " / " + frames.length;
    compare.disabled = i === 0;
    select.disabled = frame.checkbox.disabled;
    select.setAttribute("aria-pressed", String(frame.checkbox.checked));
    select.textContent = frame.checkbox.checked ? "✓ Выбран" : "Выбрать";
    save.href = frame.fullUrl;
    save.download = frame.name;
    track.querySelector("[aria-current]")?.removeAttribute("aria-current");
    track.children[i].setAttribute("aria-current", "true");
    if (rail && !stripDriving) rail.scrollTo(i, reduced);
  }
  select.onclick = () => {
    const frame = frames[gallery.currIndex];
    frame.checkbox.checked = !frame.checkbox.checked;
    onSelection();
    sync();
  };
  gallery.on("change", sync);
  gallery.on("afterInit", () => {
    gallery.element.append(panel);
    rail = EmblaCarousel(strip, {
      align: "center", containScroll: false, loop: false, startIndex: index,
      duration: reduced ? 0 : 20, watchSlides: false
    });
    rail.on("pointerDown", () => { stripDriving = true; });
    rail.on("scroll", () => {
      if (!stripDriving) return;
      const i = Math.max(0, Math.min(frames.length - 1, Math.round(rail.scrollProgress() * (frames.length - 1))));
      if (gallery.currIndex !== i) gallery.goTo(i);
    });
    rail.on("settle", () => {
      if (stripDriving) gallery.goTo(rail.selectedScrollSnap());
      stripDriving = false;
    });
    sync();
    window.addEventListener("blur", endCompare);
  });
  gallery.on("close", () => { endCompare(); panel.hidden = true; });
  gallery.on("destroy", () => {
    window.removeEventListener("blur", endCompare);
    rail?.destroy();
    onReturn(gallery.currIndex);
  });
  gallery.init();
  return gallery;
}
