(function () {
  const box = document.getElementById("messages");
  const form = document.getElementById("message-form");
  if (!box || !form) return;

  let lastId = Number(box.dataset.lastId || 0);
  const scrollDown = () => { box.scrollTop = box.scrollHeight; };
  scrollDown();

  function addMessage(m) {
    const wrap = document.createElement("div");
    wrap.className = "message";

    const avatar = document.createElement("div");
    avatar.className = "avatar";
    if (m.avatar) {
      const img = document.createElement("img");
      img.src = m.avatar;
      img.alt = "";
      img.style.cssText = "width:100%;height:100%;object-fit:cover;border-radius:50%;display:block";
      avatar.style.overflow = "hidden";
      avatar.append(img);
    } else {
      avatar.textContent = m.author.charAt(0).toUpperCase();
    }

    const body = document.createElement("div");
    body.className = "msg-body";

    const head = document.createElement("div");
    head.className = "msg-head";
    const author = document.createElement("span");
    author.className = "author";
    author.textContent = m.author;
    const time = document.createElement("span");
    time.className = "time";
    time.textContent = m.time;
    head.append(author, time);

    const text = document.createElement("div");
    text.className = "text";
    text.textContent = m.content;

    body.append(head, text);
    wrap.append(avatar, body);
    box.append(wrap);
  }

  async function poll() {
    try {
      const res = await fetch(`${box.dataset.api}?after=${lastId}`);
      if (!res.ok) return;
      const data = await res.json();
      if (!data.messages.length) return;
      const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
      data.messages.forEach((m) => { addMessage(m); lastId = m.id; });
      if (atBottom) scrollDown();
    } catch (e) { /* сеть недоступна — попробуем в следующий раз */ }
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = form.elements["content"];
    if (!input.value.trim()) return;
    await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "X-Requested-With": "XMLHttpRequest" },
    });
    input.value = "";
    await poll();
    scrollDown();
  });

  setInterval(poll, 2500);
})();
