(() => {
  const trigger = document.querySelector('.pre-open');
  const dialog = document.querySelector('.presentation');
  if (!trigger || !dialog?.showModal || !window.ResizeObserver) return;

  const article = document.querySelector('article');
  const stage = dialog.querySelector('.pre-stage');
  const previous = dialog.querySelector('.pre-previous');
  const next = dialog.querySelector('.pre-next');
  const status = dialog.querySelector('[role="status"]');
  const progress = dialog.querySelector('.pre-progress');
  const headings = 'h1,h2,h3,h4,h5,h6';
  let pages = [];
  let index = 0;
  let readingPosition;
  let ownsFullscreen = false;
  let frame;
  let measuredWidth, measuredHeight;

  function element(name, className) {
    const node = document.createElement(name);
    node.className = className;
    return node;
  }

  function isPhoto(node) {
    return node?.matches('p,.image-group') && !node.textContent.trim()
      && node.querySelector('img:not(.inline-image)') && !node.querySelector('.paper-video');
  }

  function isCaption(node) {
    if (!node?.matches('p') || node.querySelector('img')) return false;
    return (node.firstElementChild?.matches('em') && node.firstElementChild.textContent === node.textContent)
      || /^(?:fig(?:ure)?\.?|图)\s*\d/i.test(node.textContent);
  }

  // Work only on copies. A second copy of a live embed could play behind the slide.
  function blocks() {
    const source = article.querySelector('.markdown').cloneNode(true);
    for (const video of source.querySelectorAll('.paper-video')) {
      const link = video.querySelector('.video-fallback');
      link.textContent = video.getAttribute('aria-label') || link.textContent;
      video.replaceWith(link);
    }
    for (const embed of source.querySelectorAll('iframe')) {
      const link = document.createElement('a');
      link.href = embed.src;
      link.textContent = embed.title || embed.src;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      embed.replaceWith(link);
    }
    const nodes = [...source.children].filter(node => !node.matches('.markdown-blank-line'));
    const result = [];
    for (let i = 0; i < nodes.length; i++) {
      const node = nodes[i];
      if (!isPhoto(node)) {
        result.push(node);
        continue;
      }
      // Keep small, explicitly sized marks beside the opening text.
      const width = Number(node.querySelector('img').getAttribute('width'));
      if (node.children.length === 1 && width && width <= 96 && !isCaption(nodes[i + 1])) {
        node.classList.add('pre-mark');
        result.push(node);
        continue;
      }
      const images = [...node.children].filter(child => !child.matches('br'));
      while (images.length < 4 && isPhoto(nodes[i + 1]) && !isCaption(nodes[i + 2])
             && nodes[i + 1].children.length === 1) {
        images.push(nodes[++i].firstElementChild);
      }
      while (images.length) {
        const figure = element('figure', 'pre-visual');
        const grid = element('div', 'pre-images');
        grid.append(...images.splice(0, 4));
        figure.append(grid);
        if (!images.length && isCaption(nodes[i + 1])) {
          const caption = document.createElement('figcaption');
          caption.append(...nodes[++i].childNodes);
          figure.append(caption);
        }
        result.push(figure);
      }
    }
    return result;
  }

  // Measure the very nodes we will show, with the same width, styles and fonts.
  function layout(nodes) {
    const slide = element('div', 'markdown pre-slide');
    const copy = element('div', 'pre-copy');
    const visual = nodes.find(node => node.matches('figure'));
    const data = nodes.find(node => node.matches('pre,table'));
    const text = nodes.filter(node => node !== visual && node !== data);
    copy.append(...text);
    if (text.length) slide.append(copy);
    if (visual) {
      if (text.some(node => !node.matches(headings))) slide.classList.add('pre-split');
      if (nodes[0] === visual) slide.prepend(visual);
      else slide.append(visual);
    }
    if (data) {
      const area = element('div', 'pre-data');
      area.append(data);
      slide.append(area);
    }
    stage.replaceChildren(slide);
    const height = measuredHeight;
    if (!data && !visual) return slide.offsetHeight <= height ? slide : null;
    const style = getComputedStyle(slide);
    const stacked = style.flexDirection === 'column';
    const room = height - (stacked && text.length ? copy.getBoundingClientRect().height + parseFloat(style.rowGap) : 0);
    if (visual) {
      const grid = visual.firstElementChild;
      const count = grid.childElementCount;
      const columns = count === 4 ? 2 : (visual.clientWidth < 520 && count === 2 ? 1 : count);
      const rows = Math.ceil(count / columns);
      const caption = visual.querySelector('figcaption')?.getBoundingClientRect().height || 0;
      const space = room - caption - (rows - 1) * parseFloat(getComputedStyle(grid).rowGap);
      grid.style.setProperty('--cols', columns);
      // Reserve room for lazy images. A very long caption can scroll with its picture.
      const minimum = height * .35;
      grid.style.setProperty('--image-height', Math.floor(Math.max(minimum, space) / rows) + 'px');
      if (text.length && space < minimum) return null;
    }
    if (data) {
      if (text.length && room < height * .4) return null;
      const area = data.parentElement;
      area.style.maxHeight = Math.max(1, room) + 'px';
      if (area.scrollHeight > area.clientHeight || area.scrollWidth > area.clientWidth) area.tabIndex = 0;
    }
    return slide.offsetHeight <= height ? slide : null;
  }

  // Find the last fitting DOM boundary, preserving links and inline formatting.
  function split(node, prefix) {
    const list = node.matches('ul,ol');
    if (!list && !node.matches('p,blockquote')) return null;
    // Range endpoints move when layout detaches a trial slide. Rebuild them for every probe.
    function prefixRange(end) {
      const range = document.createRange();
      range.setStart(node, 0);
      range.setEnd(...end);
      return range;
    }
    const sentences = [];
    const words = [];
    if (list) {
      node.childNodes.forEach((child, i) => {
        if (child.nodeType === Node.ELEMENT_NODE && child.previousElementSibling) sentences.push([node, i]);
      });
    } else {
      const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const part = walker.currentNode;
        if (part.parentElement.closest('code,.math-inline,.katex,ul,ol')) continue;
        for (const match of part.data.matchAll(/[。！？.!?]+[”’"']?\s*|\s+|[，、,；;]|[\p{Script=Han}]/gu)) {
          const end = [part, match.index + match[0].length];
          if (/^[。！？.!?]/.test(match[0])) sentences.push(end);
          words.push(end);
        }
      }
    }
    function fitting(points) {
      let low = 0, high = points.length;
      while (low < high) {
        const mid = Math.floor((low + high) / 2);
        const trial = node.cloneNode(false);
        trial.append(prefixRange(points[mid]).cloneContents());
        if (layout([...prefix, trial])) low = mid + 1;
        else high = mid;
      }
      return points[low - 1];
    }
    let end = fitting(sentences) || fitting(words);
    // Keep unusually tall list items on their own scrollable slide.
    if (!end && !prefix.length && list) end = sentences[0];
    if (!end) return null;
    const first = node.cloneNode(false);
    first.append(prefixRange(end).extractContents());
    if (node.matches('ol')) node.start += first.children.length;
    return first;
  }

  function paginate() {
    measuredWidth = stage.clientWidth;
    measuredHeight = stage.clientHeight;
    const cover = element('div', 'pre-slide pre-cover');
    const title = document.createElement('h1');
    title.textContent = article.querySelector('h1').textContent;
    cover.append(title, article.querySelector('.post-date').cloneNode(true));
    const slides = [cover];
    let pending = [];
    let offset = 0;
    function finish() {
      if (!pending.length) return;
      // An indivisible oversized block remains reachable in the scrollable stage.
      const slide = layout(pending) || stage.firstElementChild;
      slide.dataset.offset = offset;
      offset += slide.textContent.length + slide.querySelectorAll('img').length;
      slides.push(slide);
      pending = [];
    }
    function hasBody() {
      return pending.some(item => !item.matches(headings + ',.pre-mark'));
    }

    for (const block of blocks()) {
      const visual = block.matches('figure');
      const data = block.matches('pre,table');
      if (block.matches('hr')) {
        finish();
        continue;
      }
      if ((block.matches('h1,h2,h3') || data) && hasBody()) finish();
      if (visual && pending.some(item => item.matches('figure'))) finish();
      // A heading before a picture stays with it. Never move following prose ahead of a caption.
      const endGroup = data || (visual && pending.length > 0);
      while (!layout([...pending, block])) {
        if (hasBody()) {
          const last = pending.at(-1);
          const keepHeading = last.matches(headings);
          if (keepHeading) pending.pop();
          finish();
          if (keepHeading) pending.push(last);
          continue;
        }
        if (pending.length && block.matches('ul,ol') && layout([block])) {
          finish();
          continue;
        }
        const first = split(block, pending);
        if (first) pending.push(first);
        else if (!pending.length) break;
        finish();
      }
      pending.push(block);
      if (endGroup) finish();
    }
    finish();
    return slides;
  }

  function show(position) {
    index = Math.max(0, Math.min(position, pages.length - 1));
    stage.replaceChildren(pages[index]);
    stage.scrollTo(0, 0);
    previous.disabled = index === 0;
    next.disabled = index === pages.length - 1;
    status.textContent = (index + 1) + ' / ' + pages.length;
    progress.style.strokeDashoffset = 100 * (1 - (index + 1) / pages.length);
    if (!dialog.contains(document.activeElement) || document.activeElement.disabled) stage.focus();
  }

  function reflow() {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      if (!dialog.open) return;
      const anchor = pages[index]?.dataset.offset;
      pages = paginate();
      let target = 0;
      if (anchor !== undefined) {
        while (target + 1 < pages.length && Number(pages[target + 1].dataset.offset) <= Number(anchor)) target++;
      }
      show(target);
    });
  }

  let idleTimer;
  function hideControls() {
    clearTimeout(idleTimer);
    dialog.removeAttribute('data-controls');
  }
  function revealControls() {
    clearTimeout(idleTimer);
    dialog.setAttribute('data-controls', '');
    idleTimer = setTimeout(hideControls, 2000);
  }
  dialog.addEventListener('pointermove', event => {
    if (event.pointerType !== 'touch' && (event.movementX || event.movementY)) revealControls();
  });

  const resize = new ResizeObserver(() => {
    if (stage.clientWidth !== measuredWidth || stage.clientHeight !== measuredHeight) reflow();
  });
  // The site's math renderer and its web fonts can finish after the first click.
  window.addEventListener('load', () => { if (dialog.open) reflow(); });
  document.fonts.addEventListener('loadingdone', () => { if (dialog.open) reflow(); });
  // Escape can be consumed by the browser before it reaches the dialog.
  document.addEventListener('fullscreenchange', () => {
    if (ownsFullscreen && !document.fullscreenElement && dialog.open) dialog.close();
  });
  trigger.addEventListener('click', async () => {
    readingPosition = [window.scrollX, window.scrollY];
    const root = document.documentElement;
    // A dialog cannot itself enter fullscreen. Open it above the fullscreen page.
    if (document.fullscreenEnabled && !document.fullscreenElement && root.requestFullscreen) {
      trigger.disabled = true;
      try {
        await root.requestFullscreen({navigationUI: 'hide'});
        ownsFullscreen = document.fullscreenElement === root;
      } catch {
        // Fullscreen is optional. Keep the in-page presentation when denied.
      } finally {
        trigger.disabled = false;
      }
    }
    root.classList.add('pre-active');
    dialog.showModal();
    pages = paginate();
    show(0);
    resize.observe(stage);
  });
  dialog.addEventListener('close', () => {
    hideControls();
    resize.disconnect();
    cancelAnimationFrame(frame);
    stage.replaceChildren();
    pages = [];
    if (ownsFullscreen && document.fullscreenElement === document.documentElement) {
      document.exitFullscreen().catch(() => {});
    }
    ownsFullscreen = false;
    document.documentElement.classList.remove('pre-active');
    trigger.focus({preventScroll: true});
    window.scrollTo(...readingPosition);
  });
  dialog.querySelector('.pre-close').addEventListener('click', () => dialog.close());
  function navigate(event, delta) {
    show(index + delta);
    // Pointer clicks may fade out. Tab users keep a visible, focused control.
    if (event.detail) {
      stage.focus({preventScroll: true});
      revealControls();
    }
  }
  previous.addEventListener('click', event => navigate(event, -1));
  next.addEventListener('click', event => navigate(event, 1));
  dialog.addEventListener('keydown', event => {
    if (event.metaKey || event.altKey || event.ctrlKey || event.target.closest('.pre-data')) return;
    if (event.key === ' ' && event.target.closest('button')) return;
    const delta = {ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1, ' ': event.shiftKey ? -1 : 1}[event.key];
    if (!delta) return;
    event.preventDefault();
    show(index + delta);
  });

  let touch;
  stage.addEventListener('touchstart', event => {
    touch = event.touches.length === 1 && !event.target.closest('a,.pre-data,.math-inline')
      ? event.touches[0] : null;
  }, {passive: true});
  stage.addEventListener('touchend', event => {
    if (!touch) return;
    const dx = event.changedTouches[0].clientX - touch.clientX;
    const dy = event.changedTouches[0].clientY - touch.clientY;
    touch = null;
    if (Math.hypot(dx, dy) < 10 && !event.target.closest('img')) revealControls();
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) show(index + (dx < 0 ? 1 : -1));
  });
  trigger.hidden = false;
})();
