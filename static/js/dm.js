// Личные сообщения: чат без перезагрузки страницы + голосовые и видеозвонки (WebRTC).
// Служебные сообщения звонка ходят через Django (опрос раз в секунду), сам звук/видео — напрямую между браузерами.
(function () {
  const page = document.getElementById("dm-page");
  if (!page) return;

  const $ = (id) => document.getElementById(id);
  const CSRF = page.dataset.csrf;
  const peer = { id: Number(page.dataset.peerId), name: page.dataset.peerName };
  const ME = Number(page.dataset.meId);

  // =====================================================================
  //  Чат
  // =====================================================================
  const box = $("dm-messages"), form = $("dm-form");
  let lastId = Number(box.dataset.lastId || 0);
  const scrollDown = () => { box.scrollTop = box.scrollHeight; };
  scrollDown();

  function addMessage(m) {
    if (box.querySelector(`[data-id="${m.id}"]`)) return;
    const empty = $("dm-empty");
    if (empty) empty.remove();

    const wrap = document.createElement("div");
    wrap.className = "message";
    wrap.dataset.id = m.id;
    const avatar = document.createElement("div");
    avatar.className = "avatar";
    if (m.avatar) {                       // у автора есть аватар: показываем картинку
      const img = document.createElement("img");
      img.src = m.avatar;
      img.alt = "";
      img.style.cssText = "width:100%;height:100%;object-fit:cover;border-radius:50%;display:block";
      avatar.style.overflow = "hidden";
      avatar.append(img);
    } else {                              // нет аватара: первая буква имени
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
    lastId = Math.max(lastId, m.id);
  }

  let polling = false;
  async function pollMessages() {
    if (polling) return;
    polling = true;
    try {
      const res = await fetch(`${box.dataset.api}?after=${lastId}`, { credentials: "same-origin" });
      if (!res.ok) return;
      const data = await res.json();
      if (!data.messages.length) return;
      const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
      data.messages.forEach(addMessage);
      if (atBottom) scrollDown();
    } catch (e) { /* сеть недоступна — попробуем позже */ }
    finally { polling = false; }
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = form.elements["content"];
    const text = input.value;
    if (!text.trim()) return;
    const fd = new FormData(form);
    input.value = "";
    try {
      const res = await fetch(form.action, {
        method: "POST", body: fd, headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      if (!res.ok) throw new Error(res.status);
    } catch (err) {
      input.value = text; // не отправилось — возвращаем текст
      return;
    }
    await pollMessages();
    scrollDown();
  });
  setInterval(pollMessages, 2000);

  // =====================================================================
  //  Звонки
  // =====================================================================
  const panel = $("call-panel"), statusEl = $("call-status"), titleEl = $("call-title");
  const noticeEl = $("call-notice"), unmuteBtn = $("call-unmute");
  const remoteTile = $("remote-tile"), localTile = $("local-tile");
  const remoteVideo = $("remote-video"), remoteAudio = $("remote-audio"), localVideo = $("local-video");
  const btnCall = $("btn-call"), btnVideo = $("btn-video");
  const btnMic = $("btn-mic"), btnCam = $("btn-cam"), btnHang = $("btn-hang"), btnScreen = $("btn-screen");

  const SOUNDS = page.dataset.sounds;
  const sounds = {
    join: new Audio(SOUNDS + "user_join.mp3"),
    leave: new Audio(SOUNDS + "disconnect.mp3"),
    mute: new Audio(SOUNDS + "mute.mp3"),
    unmute: new Audio(SOUNDS + "unmute.mp3"),
    incoming: new Audio(SOUNDS + "incoming.mp3"),
    outgoing: new Audio(SOUNDS + "outgoing.mp3"),
  };
  const play = (name) => { const a = sounds[name]; a.currentTime = 0; a.play().catch(() => {}); };
  const ringtone = {
    start: () => window.Ringtone && window.Ringtone.start("outgoing"), // гудки при исходящем звонке
    stop: () => window.Ringtone && window.Ringtone.stop(),
  };

  const ICE = { iceServers: [{ urls: "stun:stun.l.google.com:19302" }] };
  const callUrl = (id, action) => page.dataset.callUrl.replace("/0/", `/${id}/`).replace("ACTION", action);

  let call = null;          // { id, role: "caller" | "callee", video }
  let starting = false;     // идёт запрос микрофона / создание звонка
  let pc = null, local = null;
  let pendingIce = [];
  let syncTimer = null, clockTimer = null, tickBusy = false;
  let connectedAt = null, statusText = "";
  let remoteState = { mic: true, cam: false, screen: false };
  let screenStream = null; // поток демонстрации экрана, пока он включён
  let peerWasIn = false;   // собеседник уже был в звонке (чтобы заметить, что он вышел)

  async function post(url, data) {
    const fd = new FormData();
    Object.entries(data || {}).forEach(([k, v]) => fd.append(k, v));
    const res = await fetch(url, { method: "POST", body: fd, headers: { "X-CSRFToken": CSRF } });
    const json = await res.json().catch(() => ({}));
    if (!res.ok) { const err = new Error(String(res.status)); err.status = res.status; err.data = json; throw err; }
    return json;
  }

  function notice(text) {
    noticeEl.textContent = text;
    noticeEl.hidden = false;
    panel.hidden = false;
    clearTimeout(notice.t);
    notice.t = setTimeout(() => {
      noticeEl.hidden = true;
      if (!call) panel.hidden = true;
    }, 4500);
  }

  async function getMedia(video) {
    if (!navigator.mediaDevices || !window.RTCPeerConnection) {
      notice("Браузер не поддерживает звонки (нужен localhost или HTTPS).");
      return null;
    }
    try {
      return await navigator.mediaDevices.getUserMedia({ audio: true, video: video ? { width: { ideal: 1280 }, height: { ideal: 720 } } : false });
    } catch (e) {
      notice(video ? "Нет доступа к камере или микрофону. Разрешите их в настройках браузера." : "Нет доступа к микрофону. Разрешите его в настройках браузера.");
      return null;
    }
  }

  // Живая дорожка камеры (если камера сейчас включена)
  function camTrack() {
    return local ? local.getVideoTracks().find((t) => t.readyState !== "ended") : undefined;
  }

  function stopLocal() {
    if (local) local.getTracks().forEach((t) => t.stop());
    local = null;
  }

  // ---------- Интерфейс окна звонка ----------
  const fmt = (s) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;

  function renderStatus() {
    if (!call) return;
    if (connectedAt && pc && pc.connectionState === "connected") {
      statusEl.textContent = fmt(Math.floor((Date.now() - connectedAt) / 1000));
    } else if (connectedAt) {
      statusEl.textContent = "Переподключение…";
    } else {
      statusEl.textContent = statusText;
    }
  }

  function renderTiles() {
    const audio = local && local.getAudioTracks()[0];
    const video = camTrack();
    const sharing = !!screenStream;
    const remoteSharing = !!(call && remoteState.screen);
    localTile.classList.toggle("has-video", sharing || !!video);
    localTile.classList.toggle("screen", sharing);
    localTile.classList.toggle("muted", !!(audio && !audio.enabled));
    remoteTile.classList.toggle("has-video", !!(call && (remoteState.cam || remoteState.screen)));
    remoteTile.classList.toggle("screen", remoteSharing);
    remoteTile.classList.toggle("muted", !remoteState.mic);
    remoteTile.parentElement.classList.toggle("presenting", sharing || remoteSharing);
    btnScreen.classList.toggle("active", sharing);
  }

  function openPanel(status, rejoin) {
    statusText = status;
    peerWasIn = false;
    remoteTile.classList.remove("gone");
    remoteTile.parentElement.classList.remove("solo");
    titleEl.textContent = `Звонок · ${peer.name}`;
    noticeEl.hidden = true;
    unmuteBtn.hidden = true;
    btnMic.classList.remove("off");
    btnCam.hidden = false;                      // камеру можно включить в любом звонке
    btnCam.classList.toggle("off", !camTrack()); // «off» — камера сейчас выключена
    btnCam.classList.toggle("active", !!camTrack()); // зелёная, пока камера включена
    remoteState = { mic: true, cam: rejoin ? false : call.video, screen: false };
    btnScreen.hidden = !(navigator.mediaDevices && navigator.mediaDevices.getDisplayMedia);
    localVideo.srcObject = local;
    panel.hidden = false;
    renderTiles();
    renderStatus();
    clockTimer = setInterval(renderStatus, 1000);
    btnCall.disabled = btnVideo.disabled = true;
  }

  function closePanel(message) {
    if (message) {
      statusEl.textContent = message;
      setTimeout(() => { if (!call) panel.hidden = true; }, 1600);
    } else {
      panel.hidden = true;
    }
    btnCall.disabled = btnVideo.disabled = false;
  }

  // ---------- Начало и конец звонка ----------
  async function startCall(video) {
    if (call || starting) return;
    // Разблокируем звук синхронно по нажатию кнопки, до getUserMedia и fetch.
    if (window.Ringtone && window.Ringtone.unlock) window.Ringtone.unlock();
    starting = true;
    try {
      const media = await getMedia(video);
      if (!media) return;
      local = media;
      let data;
      try {
        data = await post(page.dataset.callStart, { video: video ? 1 : 0 });
      } catch (e) {
        stopLocal();
        notice(e.status === 409 ? `${peer.name} сейчас в другом звонке.` : "Не удалось начать звонок.");
        return;
      }
      if (data.rejoin) {
        // Вернулись в уже идущий звонок: гудков нет, сразу соединяемся
        call = { id: data.id, role: "caller", video: local.getVideoTracks().length > 0 };
        page.dataset.callActive = "1";
        page.dataset.callKind = "dm";
        pendingIce = [];
        openPanel("Соединение…", true);
      } else {
        call = { id: data.id, role: "caller", video };
        page.dataset.callActive = "1";
        page.dataset.callKind = "dm";
        pendingIce = [];
        openPanel("Звоним…");
        ringtone.start(); // гудки, пока ждём ответа
      }
      runSync();
    } finally { starting = false; }
  }

  async function acceptCall(c) {
    if (call || starting) return;
    starting = true;
    try {
      const media = await getMedia(!!c.video);
      if (!media) {
        post(callUrl(c.id, "end")).catch(() => {}); // не смогли ответить — отклоняем
        return;
      }
      local = media;
      try {
        await post(callUrl(c.id, "accept"));
      } catch (e) {
        stopLocal();
        notice("Звонок уже завершён.");
        return;
      }
      call = { id: c.id, role: "callee", video: !!c.video };
      page.dataset.callActive = "1";
      page.dataset.callKind = "dm";
      pendingIce = [];
      openPanel("Соединение…");
      runSync();
    } finally { starting = false; }
  }

  function hangup() {
    if (!call) return;
    const id = call.id;
    finish("local");
    post(callUrl(id, "end")).catch(() => {});
  }

  function finish(reason) {
    if (!call) return;
    clearInterval(syncTimer);
    clearInterval(clockTimer);
    ringtone.stop();
    stopScreenLocal();
    closePc();
    stopLocal();
    remoteVideo.srcObject = null;
    remoteAudio.srcObject = null;
    localVideo.srcObject = null;
    call = null;
    page.dataset.callActive = "0";
    connectedAt = null;
    pendingIce = [];
    const messages = {
      declined: `${peer.name} отклонил(а) звонок`,
      missed: "Нет ответа",
      cancelled: "Звонок отменён",
      hangup: "Звонок завершён",
      replaced: "Звонок завершён",
      gone: "Звонок завершён",
      lost: "Связь потеряна",
      alone: "Никого нет — звонок завершён",
      local: "Звонок завершён",
    };
    play("leave");
    closePanel(messages[reason] || "Звонок завершён");
    window.dispatchEvent(new CustomEvent("app:call-ended", { detail: { kind: "dm" } }));
  }

  // ---------- Обмен служебными сообщениями ----------
  function runSync() {
    clearInterval(syncTimer);
    syncTimer = setInterval(tick, 1000);
    tick();
  }

  // Фоновые вкладки браузер может опрашивать реже. При возвращении
  // сразу отправляем heartbeat, чтобы сервер не принял паузу за обрыв связи.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && call) tick();
  });

  async function tick() {
    if (!call || tickBusy) return;
    tickBusy = true;
    const id = call.id;
    try {
      const data = await post(callUrl(id, "sync"));
      if (!call || call.id !== id) return;
      if (data.status === "ended") { finish(data.reason); return; }
      for (const s of data.signals) await handleSignal(s);
      if (data.status === "active") {
        ringtone.stop();
        trackPeer(data);
        // Offer создаёт тот, у кого id меньше, поэтому встречных offer не бывает
        if (data.peer_in && !pc && ME < peer.id) {
          statusText = "Соединение…";
          await makeOffer();
        }
      }
    } catch (e) {
      if (e.status === 404) finish("gone"); // иначе — временная ошибка сети, пробуем снова
    } finally { tickBusy = false; }
  }

  // Следим, на месте ли собеседник. Вышел — остаёмся в звонке и ждём, пока он вернётся.
  function trackPeer(data) {
    const here = !!data.peer_in;
    if (peerWasIn && !here) {
      remoteTile.classList.add("gone");                  // иконка вышедшего пропадает
      remoteTile.parentElement.classList.add("solo");
      play("leave");
      closePc();
      remoteVideo.srcObject = null;
      remoteAudio.srcObject = null;
      connectedAt = null;
      remoteState = { mic: true, cam: false, screen: false };
      renderTiles();
    }
    peerWasIn = here;
    if (here) {
      remoteTile.classList.remove("gone");
      remoteTile.parentElement.classList.remove("solo");
    }
    if (!here) {
      const left = data.alone_left == null ? 180 : data.alone_left;
      statusText = `${peer.name} вышел(а) из звонка · автовыход через ${fmt(left)}`;
    } else if (!connectedAt && !pc) {
      statusText = "Соединение…";
    }
    renderStatus();
  }

  function send(type, payload) {
    if (!call) return;
    post(callUrl(call.id, "send"), { type, payload: JSON.stringify(payload) }).catch(() => {});
  }

  function sendState() {
    const a = local && local.getAudioTracks()[0];
    send("state", { mic: !!(a && a.enabled), cam: !!camTrack(), screen: !!screenStream });
  }

  // ---------- WebRTC ----------
  // isOfferer: true у того, кто создаёт offer. Только он заводит пустой видеоканал сам;
  // у отвечающего канал появляется из offer собеседника (см. handleSignal).
  function createPc(isOfferer) {
    const mine = new RTCPeerConnection(ICE);
    pc = mine;
    // Соединение не поднялось за 12 секунд — звонящий (меньший id) создаёт его заново
    if (ME < peer.id) {
      setTimeout(() => {
        if (call && pc === mine && mine.connectionState !== "connected") {
          closePc();
          connectedAt = null;
          statusText = "Переподключение…";
          renderStatus();
        }
      }, 12000);
    }
    local.getTracks().forEach((t) => mine.addTrack(t, local));
    // В голосовом звонке видеодорожки нет — заводим пустой видеоканал, чтобы потом
    // можно было показать экран без нового согласования соединения.
    if (isOfferer && !camTrack()) {
      mine.addTransceiver("video", { direction: "sendrecv", streams: [local] });
    }
    // Всё, что приходит от собеседника, собираем в один поток для плеера. Так видео доходит
    // и тогда, когда у собеседника во время соединения ещё не было видеодорожки.
    // Звук и картинка собеседника идут в разные элементы: если видеодорожка пустая (камеры нет),
    // <video> может не начать воспроизведение, и звук пропадал бы вместе с ним.
    const remoteA = new MediaStream(), remoteV = new MediaStream();
    remoteAudio.srcObject = remoteA;
    remoteVideo.srcObject = remoteV;
    mine.onicecandidate = (e) => { if (pc === mine && e.candidate) send("ice", e.candidate); };
    mine.ontrack = (e) => {
      if (pc !== mine) return;
      if (e.track.kind === "audio") {
        if (!remoteA.getTracks().includes(e.track)) remoteA.addTrack(e.track);
        remoteAudio.play().catch(() => { unmuteBtn.hidden = false; }); // браузер заблокировал автозвук
      } else {
        if (!remoteV.getTracks().includes(e.track)) remoteV.addTrack(e.track);
        remoteVideo.play().catch(() => {});
      }
    };
    mine.onconnectionstatechange = () => {
      if (pc !== mine) return;
      const st = mine.connectionState;
      if (st === "connected" && !connectedAt) {
        connectedAt = Date.now();
        ringtone.stop();
        play("join");
        sendState();   // сообщаем собеседнику, включены ли микрофон и камера
        renderStatus();
      } else if (st === "failed") {
        if (connectedAt) {
          // Связь была и пропала, а собеседник в звонке: пробуем соединиться заново
          closePc();
          connectedAt = null;
          statusText = "Переподключение…";
          renderStatus();
        } else {
          const id = call && call.id;
          finish("lost");
          if (id) post(callUrl(id, "end")).catch(() => {});
        }
      } else {
        renderStatus();
      }
    };
  }

  function closePc() {
    if (pc) { const old = pc; pc = null; old.close(); }
  }

  async function flushIce() {
    const list = pendingIce;
    pendingIce = [];
    for (const c of list) await pc.addIceCandidate(c).catch(() => {});
  }

  async function makeOffer() {
    createPc(true);
    // Экран уже показывался (соединение пересоздали после выхода собеседника) — отдаём его снова
    if (screenStream) await setVideoTrack(screenStream.getVideoTracks()[0]);
    await pc.setLocalDescription(await pc.createOffer());
    send("offer", pc.localDescription);
  }

  async function handleSignal(s) {
    const payload = JSON.parse(s.payload);
    if (s.type === "state") {
      remoteState = { mic: !!payload.mic, cam: !!payload.cam, screen: !!payload.screen };
      renderTiles();
    } else if (s.type === "offer") {
      closePc();
      createPc(false);
      await pc.setRemoteDescription(payload);
      // Видеоканал из offer по умолчанию «только приём». Разрешаем и отправку,
      // чтобы отвечающий тоже мог показать экран.
      const tx = videoTx(pc);
      if (tx && tx.direction !== "sendrecv") tx.direction = "sendrecv";
      if (screenStream) await setVideoTrack(screenStream.getVideoTracks()[0]);
      await flushIce();
      await pc.setLocalDescription(await pc.createAnswer());
      send("answer", pc.localDescription);
    } else if (s.type === "answer") {
      if (!pc) return;
      await pc.setRemoteDescription(payload);
      await flushIce();
    } else if (s.type === "ice") {
      if (pc && pc.remoteDescription) await pc.addIceCandidate(payload).catch(() => {});
      else pendingIce.push(payload); // кандидат пришёл раньше offer/answer — подержим
    }
  }

  // ---------- Демонстрация экрана ----------
  // Видеоканал в соединении: у него есть sender, в который можно подставить любую дорожку.
  function videoTx(p) {
    return p && p.getTransceivers().find((t) => t.receiver.track && t.receiver.track.kind === "video");
  }
  async function setVideoTrack(track, p) {
    const tx = videoTx(p || pc);
    if (tx) await tx.sender.replaceTrack(track);
  }

  // Остановить показ без обращения к соединению (когда звонок уже закрывается)
  function stopScreenLocal() {
    if (!screenStream) return;
    screenStream.getTracks().forEach((t) => { t.onended = null; t.stop(); });
    screenStream = null;
    btnScreen.classList.remove("active");
  }

  async function stopScreen() {
    if (!screenStream) return;
    stopScreenLocal();
    // Возвращаем камеру (в видеозвонке) или пустую дорожку (в голосовом)
    await setVideoTrack(camTrack() || null);
    localVideo.srcObject = local;
    renderTiles();
    sendState();
  }

  async function toggleScreen() {
    if (!call || !pc) { notice("Демонстрация экрана доступна во время разговора."); return; }
    if (screenStream) { await stopScreen(); return; }
    let stream;
    try {
      stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
    } catch (e) { return; } // человек закрыл окно выбора экрана
    screenStream = stream;
    const track = stream.getVideoTracks()[0];
    track.onended = () => stopScreen();   // нажал «Прекратить доступ» в самом браузере
    await setVideoTrack(track);
    localVideo.srcObject = screenStream;
    renderTiles();
    sendState();
  }

  // ---------- Кнопки ----------
  btnCall.addEventListener("click", () => startCall(false));
  btnVideo.addEventListener("click", () => startCall(true));
  btnHang.addEventListener("click", hangup);
  btnScreen.addEventListener("click", toggleScreen);

  btnMic.addEventListener("click", () => {
    const t = local && local.getAudioTracks()[0];
    if (!t) return;
    t.enabled = !t.enabled;
    btnMic.classList.toggle("off", !t.enabled);
    play(t.enabled ? "unmute" : "mute");
    renderTiles();
    sendState();
  });

  // ---------- Камера (можно включать и выключать в любом звонке) ----------
  // Видеоканал в соединении есть всегда, поэтому новая дорожка просто подставляется в него,
  // без повторного согласования. Выключение останавливает камеру совсем (гаснет лампочка).
  let camBusy = false;

  async function cameraOff() {
    const t = camTrack();
    if (!t) return;
    t.onended = null;
    t.stop();
    local.removeTrack(t);
    if (!screenStream) await setVideoTrack(null);   // во время показа экрана канал занят экраном
    btnCam.classList.add("off");
    btnCam.classList.remove("active");
    renderTiles();
    sendState();
  }

  async function cameraOn() {
    let media;
    try {
      media = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 } } });
    } catch (e) {
      notice("Нет доступа к камере. Разрешите её в настройках браузера.");
      return;
    }
    const t = media.getVideoTracks()[0];
    if (!call || !local) { media.getTracks().forEach((x) => x.stop()); return; } // звонок уже закончился
    t.onended = () => { if (call) cameraOff(); };    // камеру отключили или выдернули
    local.addTrack(t);
    if (!screenStream) await setVideoTrack(t);
    btnCam.classList.remove("off");
    btnCam.classList.add("active");
    renderTiles();
    sendState();
  }

  btnCam.addEventListener("click", async () => {
    if (!call || camBusy) return;
    camBusy = true;
    try { await (camTrack() ? cameraOff() : cameraOn()); } finally { camBusy = false; }
  });

  unmuteBtn.addEventListener("click", () => {
    remoteAudio.play().then(() => { unmuteBtn.hidden = true; }).catch(() => {});
  });

  // Переходы по ссылкам во время звонка обрабатывает persistent_navigation.js:
  // он переносит панель звонка в общий dock и не уничтожает WebRTC-соединение.
  // При полной перезагрузке/закрытии вкладки браузерный JS-контекст всё равно завершится.

  // Баннер «Присоединиться»: звонок идёт, а я из него вышел
  const rejoinBar = $("call-rejoin"), btnRejoin = $("btn-rejoin");
  let rejoinVideo = false;
  window.addEventListener("calls:poll", (e) => {
    const active = (e.detail.active || []).find((c) => c.peer_id === peer.id);
    rejoinVideo = !!(active && active.video);
    rejoinBar.hidden = !active || !!call || starting;
  });
  btnRejoin.addEventListener("click", () => { rejoinBar.hidden = true; startCall(rejoinVideo); });

  // ---------- На весь экран: кнопка в углу плитки и двойной клик ----------
  function toggleFullscreen(el) {
    if (document.fullscreenElement) { document.exitFullscreen(); return; }
    const req = el.requestFullscreen || el.webkitRequestFullscreen;
    if (req) Promise.resolve(req.call(el)).catch(() => {});
  }
  document.querySelectorAll(".call-tile").forEach((tile) => {
    tile.addEventListener("dblclick", () => { if (tile.classList.contains("has-video")) toggleFullscreen(tile); });
    const b = tile.querySelector(".fs-btn");
    if (b) b.addEventListener("click", () => toggleFullscreen(tile));
  });

  // Доступ для calls.js (окно входящего звонка)
  window.DMCall = { peerId: peer.id, busy: () => !!call || starting, accept: acceptCall };

  // Пришли по кнопке «Принять» с другой страницы: /dm/<id>/?accept=<call>&video=1
  const q = new URLSearchParams(location.search);
  if (q.get("accept")) {
    const c = { id: Number(q.get("accept")), video: q.get("video") === "1" };
    history.replaceState(null, "", location.pathname);
    acceptCall(c);
  }
})();
