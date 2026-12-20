(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const strings = JSON.parse($('translations').textContent);
  let lang = document.documentElement.lang;
  function paint(node) {
    const {i18n, i18nPlaceholder, i18nAriaLabel} = node.dataset;
    if (i18n) {
      node.textContent = strings[i18n][lang].replace(/\{(\w+)\}/g, (_, field) => node.dataset[field]);
      if (node.id === 'progressText') $('progressBar').setAttribute('aria-valuetext', node.textContent);
    }
    if (i18nPlaceholder) node.placeholder = strings[i18nPlaceholder][lang];
    if (i18nAriaLabel) node.setAttribute('aria-label', strings[i18nAriaLabel][lang]);
  }
  function labelUI(node, key, values = {}) {
    Object.assign(node.dataset, values);
    node.dataset.i18n = key;
    paint(node);
  }
  function literal(node, value) {
    delete node.dataset.i18n;
    node.textContent = value;
  }
  const languages = new EventSource('/api/student-language');
  languages.onmessage = ({data}) => {
    if (lang === data || !Object.hasOwn(strings.title, data)) return;
    lang = document.documentElement.lang = data;
    document.querySelectorAll('[data-i18n],[data-i18n-placeholder],[data-i18n-aria-label]').forEach(paint);
  };
  let socket, reconnectTimer, ackTimer, retryDelay = 1000;
  let questionDeadline = null;
  let current = null, accepted = false, pending = false, finished = false, changingName = false;
  let name = sessionStorage.getItem('student_name') || '';
  let studentId = sessionStorage.getItem('student_id') || '';
  $('nameInput').value = name;

  function connection(state, label) {
    $('connection').dataset.state = state;
    labelUI($('connectionText'), label);
    $('offlineBanner').hidden = state !== 'offline';
    updateSubmit();
  }
  function panels(active) {
    for (const id of ['joinPanel', 'statePanel', 'questionPanel']) $(id).hidden = id !== active;
  }
  function title(heading, description) {
    labelUI($('pageTitle'), heading);
    labelUI($('pageDescription'), description);
  }
  function showWaiting() {
    questionDeadline = null;
    current = null; pending = false; accepted = false; finished = false;
    clearTimeout(ackTimer);
    panels('statePanel');
    title('connected', 'automatic');
    labelUI($('stateTitle'), 'waiting');
    labelUI($('stateCopy'), 'registered');
    $('stateIcon').textContent = '○';
    $('changeNameBtn').hidden = false;
    $('sideCard').dataset.active = 'false';
  }
  function showFinished() {
    questionDeadline = null;
    current = null; pending = false; accepted = false; finished = true;
    clearTimeout(ackTimer);
    panels('statePanel');
    title('finished', 'thanks');
    labelUI($('stateTitle'), 'done');
    labelUI($('stateCopy'), 'results');
    $('stateIcon').textContent = '✓';
    $('changeNameBtn').hidden = true;
    $('sideCard').dataset.active = 'false';
    $('stateTitle').focus();
  }
  function value() {
    if (!current) return null;
    if (current.type === 'matching') {
      const selections = [...$('options').querySelectorAll('select')];
      return selections.some(input => input.value === '') ? null : selections.map(input => Number(input.value));
    }
    if (current.type === 'short_answer') return $('shortAnswerInput').value.trim();
    const inputs = [...$('options').querySelectorAll('input:checked')];
    if (current.type === 'true_false') return inputs.length ? current.answers[Number(inputs[0].value)] : null;
    return inputs.map(input => Number(input.value));
  }
  function updateSubmit() {
    const answer = value();
    const empty = answer === null || answer === '' || (Array.isArray(answer) && !answer.length);
    $('sendBtn').disabled = !current || (questionDeadline !== null && performance.now() >= questionDeadline) || empty || accepted || pending || socket?.readyState !== WebSocket.OPEN;
  }
  function updateCountdown() {
    if (!current || questionDeadline === null) {
      literal($('questionTimer'), '');
      return;
    }
    const seconds = Math.max(0, Math.ceil((questionDeadline - performance.now()) / 1000));
    labelUI($('questionTimer'), 'timer', {seconds});
    $('questionTimer').dataset.urgent = String(seconds <= 10);
    if (seconds === 0 && !accepted) {
      $('answers').disabled = true;
      labelUI($('answerStatus'), pending ? 'expiredPending' : 'expired');
      $('sendBtn').disabled = true;
    }
  }
  setInterval(updateCountdown, 200);
  function showQuestion(data) {
    const same = current?.id === data.question.id;
    const draft = same ? value() : null;
    clearTimeout(ackTimer);
    current = data.question; pending = false; accepted = Boolean(data.answered); finished = false;
    questionDeadline = typeof data.remaining_seconds === 'number' ? performance.now() + data.remaining_seconds * 1000 : null;
    panels('questionPanel');
    title('think', 'read');
    $('sideCard').dataset.active = 'true';
    labelUI($('progressText'), 'number', {index: data.index + 1, total: data.total});
    labelUI($('questionType'), current.type === 'short_answer' ? 'short' : current.type === 'true_false' ? 'boolean' : 'choice');
    const progress = Math.round((data.index + 1) / data.total * 100);
    $('progressBar').setAttribute('aria-valuenow', String(progress));
    $('progressBar').setAttribute('aria-valuetext', $('progressText').textContent);
    $('progressFill').style.width = `${progress}%`;
    if (current.title) literal($('questionTitle'), current.title); else labelUI($('questionTitle'), 'question');
    $('questionText').textContent = current.text;
    $('questionText').hidden = current.title === current.text;
    $('options').replaceChildren();
    const saved = accepted ? data.answer : draft;
    if (current.type === 'matching') {
      labelUI($('questionType'), 'matching');
      labelUI($('answerHint'), 'matchHint');
      current.answers.forEach((text, index) => {
        const label = document.createElement('label'); label.className = 'option';
        const caption = document.createElement('span'); caption.className = 'option-text'; caption.textContent = text;
        const select = document.createElement('select'); select.className = 'text-input';
        select.setAttribute('aria-label', text);
        const prompt = new Option('', ''); labelUI(prompt, 'select'); select.add(prompt);
        current.matching_choices.forEach((choice, value) => select.add(new Option(choice, String(value))));
        if (Array.isArray(saved) && Number.isInteger(saved[index])) select.value = String(saved[index]);
        label.append(caption, select); $('options').append(label);
      });
    } else if (current.type === 'short_answer') {
      labelUI($('answerHint'), 'type');
      const input = document.createElement('input');
      input.className = 'text-input'; input.id = 'shortAnswerInput'; input.type = 'text'; input.maxLength = 2000;
      input.dataset.i18nAriaLabel = input.dataset.i18nPlaceholder = 'answer'; paint(input); input.autocomplete = 'off';
      input.value = typeof saved === 'string' ? saved : '';
      $('options').append(input);
    } else {
      labelUI($('answerHint'), current.multiple ? 'many' : 'one');
      current.answers.forEach((text, index) => {
        const label = document.createElement('label'); label.className = 'option';
        const input = document.createElement('input'); input.type = current.multiple ? 'checkbox' : 'radio';
        input.name = 'answer'; input.value = String(index);
        input.checked = current.type === 'true_false' ? saved === text : Array.isArray(saved) && saved.includes(index);
        const caption = document.createElement('span'); caption.className = 'option-text';
        if (current.type === 'true_false') labelUI(caption, text === 'TRUE' ? 'yes' : 'no'); else caption.textContent = text;
        label.append(input, caption); $('options').append(label);
      });
    }
    $('answers').disabled = accepted;
    $('answerStatus').dataset.tone = '';
    labelUI($('answerStatus'), accepted ? 'savedWait' : 'hint');
    labelUI($('sendBtn'), accepted ? 'saved' : 'submit');
    updateCountdown();
    updateSubmit();
    if (!same) $('questionTitle').focus();
  }
  function connect() {
    clearTimeout(reconnectTimer);
    if (socket && [WebSocket.OPEN, WebSocket.CONNECTING].includes(socket.readyState)) return;
    changingName = false;
    connection('connecting', 'connecting');
    const params = new URLSearchParams({name});
    if (studentId) params.set('student_id', studentId);
    socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/student?${params}`);
    const active = socket;
    socket.onmessage = event => {
      if (socket !== active) return;
      const data = JSON.parse(event.data);
      if (data.type === 'joined') {
        const lostSession = studentId && studentId !== data.student_id;
        studentId = data.student_id;
        sessionStorage.setItem('student_id', studentId);
        sessionStorage.setItem('student_name', name);
        literal($('studentName'), name);
        retryDelay = 1000;
        connection('online', 'online');
        $('joinBtn').disabled = false; $('nameInput').disabled = false;
        if (!data.test_started && !data.test_finished) {
          showWaiting();
          if (lostSession) labelUI($('stateCopy'), 'lost');
        }
      } else if (data.type === 'question') showQuestion(data);
      else if (data.type === 'finished') showFinished();
      else if (data.type === 'reset') showWaiting();
      else if (data.type === 'answer_saved' && data.question_id === current?.id) {
        clearTimeout(ackTimer); accepted = true; pending = false;
        $('answers').disabled = true;
        $('answerStatus').dataset.tone = '';
        labelUI($('answerStatus'), 'savedWait');
        labelUI($('sendBtn'), 'saved'); updateSubmit();
      } else if (data.type === 'error') {
        if (data.question_id && data.question_id !== current?.id) return;
        clearTimeout(ackTimer); pending = false;
        labelUI($('answerStatus'), 'rejected');
        $('answerStatus').dataset.tone = 'error';
        labelUI($('sendBtn'), 'submit');
        $('answers').disabled = accepted; updateSubmit();
      }
    };
    socket.onclose = event => {
      if (socket !== active || changingName) return;
      clearTimeout(ackTimer); pending = false;
      $('answers').disabled = accepted;
      labelUI($('sendBtn'), accepted ? 'saved' : 'submit');
      connection('offline', 'disconnected');
      $('joinBtn').disabled = false; $('nameInput').disabled = false;
      if (event.code === 4403) {
        location.reload(); // Show the server's timed Wi-Fi access denial page.
        return;
      }
      if (event.code === 4001) {
        labelUI($('offlineBanner').querySelector('p'), 'tab');
        return;
      }
      labelUI($('offlineBanner').querySelector('p'), 'offline');
      reconnectTimer = setTimeout(connect, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 8000);
    };
    socket.onerror = () => socket === active && active.close();
  }
  $('joinForm').addEventListener('submit', event => {
    event.preventDefault();
    name = $('nameInput').value.trim();
    if (!name) { $('nameInput').focus(); return; }
    $('joinBtn').disabled = true; $('nameInput').disabled = true;
    labelUI($('joinStatus'), 'joining');
    connect();
  });
  $('options').addEventListener('input', updateSubmit);
  $('options').addEventListener('change', updateSubmit);
  $('answerForm').addEventListener('submit', event => {
    event.preventDefault();
    updateSubmit();
    if ($('sendBtn').disabled) return;
    pending = true; $('answers').disabled = true;
    $('answerStatus').dataset.tone = '';
    labelUI($('answerStatus'), 'pending');
    labelUI($('sendBtn'), 'saving'); updateSubmit();
    socket.send(JSON.stringify({type: 'answer', question_id: current.id, value: value()}));
    ackTimer = setTimeout(() => {
      // Reconnect to ask the server whether it stored the answer before retrying.
      labelUI($('answerStatus'), 'checking');
      socket.close();
    }, 10000);
  });
  $('retryBtn').addEventListener('click', connect);
  $('changeNameBtn').addEventListener('click', () => {
    changingName = true; clearTimeout(reconnectTimer); socket?.close(); socket = null;
    // Tell the next connection to update this participant's display name.
    panels('joinPanel'); connection('idle', 'local');
    title('who', 'identify');
    literal($('joinStatus'), ''); $('nameInput').focus();
  });
  setInterval(() => {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({type: 'ping'}));
  }, 20000);
  if (name && studentId) {
    panels('statePanel'); $('changeNameBtn').hidden = true;
    labelUI($('stateTitle'), 'returning');
    labelUI($('stateCopy'), 'restoring');
    literal($('studentName'), name);
    connect();
  }
})();
