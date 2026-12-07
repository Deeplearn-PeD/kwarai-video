// Code tab of the shot page: a Monaco editor (the editor of VS Code) with syntax highlighting, save on Ctrl+S,
// and completions for the Blender API, Three.js and the shot's assets. Falls back to the plain textarea if
// Monaco cannot be loaded (e.g. offline).
(function () {
  'use strict';
  const host = document.getElementById('monaco');
  const textarea = document.getElementById('code-text');
  const form = document.getElementById('code-form');
  if (!host || !textarea || !form) return;
  const cfg = JSON.parse(host.dataset.config || '{}');
  const statusEl = document.getElementById('code-status');
  const versionInput = document.getElementById('code-version');
  const notice = document.getElementById('code-notice');
  let editor = null;
  let version = cfg.version || '';  // version of the scene file the editor content is based on
  // Start from the code embedded in the page, not the textarea, which browsers may restore to an old value.
  const initial = document.getElementById('code-initial');
  if (initial) textarea.value = JSON.parse(initial.textContent);
  if (versionInput) versionInput.value = version;

  // ----- saving ------------------------------------------------------------------------------------------
  const value = () => (editor ? editor.getValue() : textarea.value);
  function setStatus(text, cls) { statusEl.textContent = text; statusEl.className = cls || 'muted'; }
  function setDirty(dirty) {
    window.kwCodeDirty = dirty;
    setStatus(dirty ? 'Unsaved changes' : 'Saved', dirty ? 'warn-text' : 'muted');
  }
  function setVersion(v) { version = v; if (versionInput) versionInput.value = v; }
  // What the page says about the code (line count, "Generate" or "Revise") is rendered when the page loads;
  // keep it true as the code changes here.
  function describeCode() {
    const note = document.getElementById('code-note-text');
    const lines = value() ? value().trim().split('\n').length : 0;
    if (note) {
      note.textContent = lines ? `${lines} lines in ` : 'none yet';
      if (lines) {
        const file = document.createElement('code');
        file.textContent = cfg.sceneFile || '';
        note.append(file);
      }
    }
    const go = document.getElementById('codegen-go');
    if (go && !go.disabled) go.textContent = lines ? 'Revise code' : 'Generate with LLM';
    // The Three.js live preview is only put on the page once there is code to run.
    const placeholder = document.getElementById('live-placeholder');
    if (lines && placeholder) {
      const frame = document.createElement('iframe');
      frame.id = 'live';
      frame.className = 'live';
      frame.title = 'Three.js live preview';
      frame.src = cfg.saveUrl.replace(/\/code$/, '') + '/threejs/live';
      placeholder.replaceWith(frame);
    }
  }
  function setValue(code) {
    if (editor) {
      // Replace the content as an edit, so Ctrl+Z can bring the previous text back.
      const model = editor.getModel();
      editor.pushUndoStop();
      editor.executeEdits('kwarai', [{ range: model.getFullModelRange(), text: code }]);
      editor.pushUndoStop();
    }
    textarea.value = code;
  }
  async function loadLatest(reason) {
    const [codeResp, verResp] = await Promise.all([
      fetch(`${cfg.saveUrl}/raw`, { cache: 'no-store' }), fetch(`${cfg.saveUrl}/version`, { cache: 'no-store' }),
    ]);
    setValue(await codeResp.text());
    setVersion((await verResp.json()).version);
    setDirty(false);
    hideNotice();
    setStatus(reason || 'Loaded the latest code');
    describeCode();
    const live = document.getElementById('live');
    if (live) live.src = live.src;
  }
  function hideNotice() { notice.hidden = true; notice.innerHTML = ''; }
  function showConflict(message) {
    notice.innerHTML = '';
    const text = document.createElement('span');
    text.textContent = message;
    const load = document.createElement('button');
    load.type = 'button'; load.className = 'small'; load.textContent = 'Load the latest code';
    load.onclick = () => loadLatest('Loaded the latest code (your unsaved edits were replaced; Ctrl+Z undoes)');
    const keep = document.createElement('button');
    keep.type = 'button'; keep.className = 'small outline secondary'; keep.textContent = 'Overwrite it with mine';
    keep.onclick = () => save(true);
    notice.append(text, load, keep);
    notice.hidden = false;
  }
  async function save(force = false) {
    setStatus('Saving…');
    try {
      const body = new URLSearchParams({ code: value(), version });
      if (force) body.set('force', '1');
      const resp = await fetch(cfg.saveUrl, { method: 'POST', body, headers: { 'X-Fetch': '1' } });
      if (resp.status === 409) {
        setStatus('Not saved: the code changed elsewhere', 'bad-text');
        showConflict('The code was changed since you opened it (by the LLM or an auto-repair).');
        return;
      }
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      textarea.value = value();
      setVersion(data.version);
      setDirty(false);
      hideNotice();
      setStatus(`Saved · ${data.lines} lines`);
      describeCode();
      const live = document.getElementById('live');
      if (live) live.src = live.src;
    } catch (err) {
      setStatus(`Save failed: ${err.message}`, 'bad-text');
    }
  }
  form.addEventListener('submit', (e) => { e.preventDefault(); save(); });
  window.kwSaveCode = save;
  // A page restored from the browser's back/forward cache may hold old code: re-check right away.
  window.addEventListener('pageshow', (e) => { if (e.persisted) checkForChanges(); });
  textarea.addEventListener('input', () => setDirty(true));
  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 's' && !host.closest('[hidden]')) { e.preventDefault(); save(); }
  });
  window.addEventListener('beforeunload', (e) => { if (window.kwCodeDirty) { e.preventDefault(); e.returnValue = ''; } });

  // Watch for changes made outside the editor (LLM generation, revision, auto-repair during a render).
  async function checkForChanges() {
    if (host.closest('[hidden]') && textarea.closest('[hidden]')) return;  // Code tab not shown
    try {
      const resp = await fetch(`${cfg.saveUrl}/version`, { cache: 'no-store' });
      const latest = (await resp.json()).version;
      if (!latest || latest === version) return;
      if (window.kwCodeDirty) {
        if (notice.hidden) showConflict('The code was changed elsewhere (by the LLM or an auto-repair) while you were editing.');
      } else {
        await loadLatest('Updated with the latest code (changed by the LLM or an auto-repair)');
      }
    } catch (err) { /* offline or server restarting: try again later */ }
  }
  setInterval(checkForChanges, 4000);
  window.addEventListener('focus', checkForChanges);

  // ----- asking the LLM (a background job whose reply streams in) -------------------------------------------
  function toast(level, text) {
    document.body.dispatchEvent(new CustomEvent('kw-toast', { detail: { toasts: [{ level, text }] } }));
  }
  const llm = document.getElementById('llm');
  const codegenForm = document.getElementById('codegen-form');
  if (llm && codegenForm) {
    const go = document.getElementById('codegen-go');
    const cancelButton = document.getElementById('codegen-cancel');
    const statusLine = document.getElementById('llm-status');
    const clock = document.getElementById('llm-clock');
    const stream = document.getElementById('llm-stream');
    let source = null, jobId = '', startedAt = 0, clockTimer = null;

    const setBusy = (busy, label) => {
      go.disabled = busy;
      cancelButton.hidden = !busy;
      if (busy) go.textContent = label || 'Waiting for the LLM…'; else describeCode();
    };
    const tick = () => {
      const s = Math.round((Date.now() - startedAt) / 1000);
      clock.textContent = `${Math.floor(s / 60)} m ${s % 60} s`;
    };
    const detach = () => {
      if (source) { source.close(); source = null; }
      clearInterval(clockTimer);
      clockTimer = null;
    };
    const finish = (status, level, message) => {
      detach();
      setBusy(false);
      statusLine.textContent = status;
      jobId = '';
      if (message) toast(level, message);
    };
    const connect = (id) => {
      detach();
      jobId = id;
      llm.hidden = false;
      stream.textContent = '';
      statusLine.textContent = 'The LLM is working…';
      startedAt = Date.now();
      clockTimer = setInterval(tick, 1000);
      tick();
      setBusy(true, 'Waiting for the LLM…');
      source = new EventSource(`${llm.dataset.jobsUrl}/${id}/events`);
      source.addEventListener('state', (e) => { stream.textContent = JSON.parse(e.data).text || ''; });
      source.addEventListener('delta', (e) => {
        stream.textContent += JSON.parse(e.data).text;
        stream.scrollTop = stream.scrollHeight;
        statusLine.textContent = 'The LLM is writing…';
      });
      source.addEventListener('restart', () => {
        stream.textContent = '';
        statusLine.textContent = 'The request failed on the way; asking again…';
      });
      source.addEventListener('done', async (e) => {
        const data = JSON.parse(e.data);
        const note = (data.explanation || '').split('\n')[0].slice(0, 200);
        finish('Done. The editor now holds the new code.', 'ok', 'Code updated' + (note ? `: ${note}` : ''));
        await loadLatest('Loaded the code the LLM wrote');
      });
      source.addEventListener('error', (e) => {  // our `error` event carries data; a connection problem does not
        if (!e.data) { if (source && source.readyState === EventSource.CLOSED) finish('Connection lost; reload to reconnect.', 'warn'); return; }
        const data = JSON.parse(e.data);
        finish(data.state === 'cancelled' ? 'Cancelled' : 'Failed', data.state === 'cancelled' ? 'warn' : 'bad', data.message);
      });
    };

    codegenForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (codegenForm.dataset.busy) return false;
      if (window.kwCodeDirty && !confirm('You have unsaved code changes, and the LLM answer will replace them. Continue?')) return false;
      codegenForm.dataset.busy = '1';
      try {
        const resp = await fetch(codegenForm.action, {
          method: 'POST', body: new FormData(codegenForm), headers: { 'X-Fetch': '1' },
        });
        if (resp.status === 202) {
          const data = await resp.json();
          codegenForm.querySelector('textarea').value = '';
          connect(data.job.id);
        } else if (resp.redirected) {
          location.reload();  // a validation message is waiting in a flash cookie
        } else {
          toast('bad', (await resp.text()).trim() || `HTTP ${resp.status}`);
        }
      } catch (err) {
        toast('bad', `Could not reach the server: ${err.message}`);
      } finally {
        delete codegenForm.dataset.busy;
      }
    });
    cancelButton.addEventListener('click', () => {
      if (jobId) fetch(`${llm.dataset.jobsUrl}/${jobId}/cancel`, { method: 'POST', headers: { 'X-Fetch': '1' } }).catch(() => {});
    });
    if (llm.dataset.job) connect(llm.dataset.job);  // the page was (re)loaded while a job was running
  }

  // ----- still preview of a Blender shot ----------------------------------------------------------------
  const previewGo = document.getElementById('preview-go');
  if (previewGo) {
    const frameInput = document.getElementById('preview-frame-no');
    const target = document.getElementById('preview-frame');
    previewGo.addEventListener('click', async () => {
      previewGo.disabled = true;
      target.setAttribute('aria-busy', 'true');
      await save();  // the preview renders the saved code, so save the editor's content first
      htmx.ajax('POST', previewGo.dataset.url, { target: '#' + target.id, swap: 'morph:innerHTML', values: { frame: frameInput.value } });
    });
    document.body.addEventListener('htmx:afterRequest', (e) => {
      if (e.detail && e.detail.requestConfig && e.detail.requestConfig.path === previewGo.dataset.url) {
        previewGo.disabled = false;
        target.removeAttribute('aria-busy');
      }
    });
  }

  // ----- completion data ---------------------------------------------------------------------------------
  const assetNames = (cfg.assets || []).map((a) => a.name);

  // Common Blender Python API paths. Monaco also suggests words already in the file.
  const BPY = {
    'bpy': ['data', 'ops', 'context', 'types', 'props', 'utils', 'app', 'path', 'msgbus'],
    'bpy.data': ['objects', 'meshes', 'materials', 'cameras', 'lights', 'worlds', 'images', 'textures',
      'collections', 'node_groups', 'actions', 'curves', 'fonts', 'scenes', 'texts', 'armatures', 'particles'],
    'bpy.data.objects': ['new', 'remove', 'get'],
    'bpy.data.meshes': ['new', 'remove'],
    'bpy.data.materials': ['new', 'remove'],
    'bpy.data.cameras': ['new'],
    'bpy.data.lights': ['new'],
    'bpy.data.worlds': ['new'],
    'bpy.data.images': ['load', 'new'],
    'bpy.data.curves': ['new'],
    'bpy.data.fonts': ['load'],
    'bpy.data.collections': ['new'],
    'bpy.data.actions': ['new'],
    'bpy.ops': ['mesh', 'object', 'curve', 'import_scene', 'wm', 'transform', 'anim', 'node', 'material'],
    'bpy.ops.mesh': ['primitive_cube_add', 'primitive_uv_sphere_add', 'primitive_ico_sphere_add',
      'primitive_cylinder_add', 'primitive_cone_add', 'primitive_torus_add', 'primitive_plane_add',
      'primitive_circle_add', 'primitive_grid_add', 'primitive_monkey_add'],
    'bpy.ops.object': ['select_all', 'delete', 'duplicate', 'join', 'shade_smooth', 'shade_flat',
      'modifier_add', 'modifier_apply', 'origin_set', 'parent_set', 'transform_apply', 'text_add',
      'camera_add', 'light_add', 'empty_add'],
    'bpy.ops.curve': ['primitive_bezier_curve_add', 'primitive_bezier_circle_add', 'primitive_nurbs_path_add'],
    'bpy.ops.import_scene': ['gltf', 'fbx'],
    'bpy.ops.wm': ['obj_import', 'stl_import', 'ply_import'],
    'bpy.context': ['scene', 'object', 'active_object', 'selected_objects', 'view_layer', 'collection'],
    'bpy.context.scene': ['camera', 'world', 'frame_start', 'frame_end', 'frame_current', 'render', 'eevee',
      'cycles', 'collection', 'objects', 'frame_set', 'view_settings'],
    'scene': ['camera', 'world', 'frame_start', 'frame_end', 'frame_current', 'render', 'eevee', 'cycles',
      'collection', 'objects', 'frame_set', 'view_settings'],
    'math': ['pi', 'tau', 'sin', 'cos', 'tan', 'radians', 'degrees', 'sqrt', 'floor', 'ceil', 'atan2', 'hypot', 'exp'],
    'random': ['seed', 'random', 'uniform', 'randint', 'choice', 'gauss'],
  };
  // Members suggested after any `something.` in Python (object/material/node idioms), shown last.
  const BPY_MEMBERS = ['location', 'rotation_euler', 'scale', 'keyframe_insert', 'data', 'parent', 'name',
    'hide_render', 'modifiers', 'constraints', 'materials', 'node_tree', 'nodes', 'links', 'inputs', 'outputs',
    'default_value', 'use_nodes', 'animation_data', 'fcurves', 'keyframe_points', 'interpolation',
    'collection', 'objects', 'link', 'new', 'energy', 'color', 'lens', 'body', 'extrude', 'bevel_depth',
    'from_pydata', 'update', 'polygons', 'vertices', 'matrix_world', 'evaluated_get', 'colorspace_settings'];
  const KW_KEYS = ['width', 'height', 'fps', 'frame_start', 'frame_end', 'duration', 'seed', 'engine', 'assets'];
  const CTX_KEYS = ['THREE', 'renderer', 'width', 'height', 'fps', 'duration', 'seed', 'random', 'assets'];
  const THREE_ADDONS = ['loaders/GLTFLoader.js', 'loaders/OBJLoader.js', 'loaders/FBXLoader.js',
    'loaders/STLLoader.js', 'loaders/PLYLoader.js', 'loaders/RGBELoader.js', 'loaders/EXRLoader.js',
    'loaders/TTFLoader.js', 'loaders/FontLoader.js', 'geometries/TextGeometry.js',
    'geometries/RoundedBoxGeometry.js', 'math/SimplexNoise.js', 'math/ImprovedNoise.js',
    'utils/BufferGeometryUtils.js', 'objects/Water.js', 'objects/Sky.js', 'curves/NURBSCurve.js'];
  let threeKeys = [];  // filled from the real three.module.js exports

  // ----- Monaco -------------------------------------------------------------------------------------------
  const base = cfg.monacoBase;
  window.MonacoEnvironment = {
    getWorkerUrl: () => 'data:text/javascript;charset=utf-8,' + encodeURIComponent(
      `self.MonacoEnvironment = { baseUrl: '${base}/' }; importScripts('${base}/vs/base/worker/workerMain.js');`),
  };
  const loader = document.createElement('script');
  loader.src = `${base}/vs/loader.js`;
  loader.onload = () => {
    window.require.config({ paths: { vs: `${base}/vs` } });
    window.require(['vs/editor/editor.main'], init, () => setStatus('Plain editor (could not load Monaco)'));
  };
  loader.onerror = () => setStatus('Plain editor (could not load Monaco)');
  document.head.appendChild(loader);

  function init() {
    const monaco = window.monaco;
    const dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    host.hidden = false;
    textarea.hidden = true;
    editor = monaco.editor.create(host, {
      value: textarea.value,
      language: cfg.language,
      theme: dark ? 'vs-dark' : 'vs',
      automaticLayout: true,
      fontSize: 13,
      tabSize: cfg.language === 'python' ? 4 : 2,
      insertSpaces: true,
      scrollBeyondLastLine: false,
      minimap: { enabled: true },
      wordBasedSuggestions: 'currentDocument',
      quickSuggestions: { other: true, comments: false, strings: true },
    });
    editor.onDidChangeModelContent(() => setDirty(true));
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => save());
    window.kwCodeDirty = false;

    if (cfg.language === 'javascript') {
      // The scene imports 'three' from a CDN; don't flag that as an error.
      monaco.languages.typescript.javascriptDefaults.setDiagnosticsOptions({ noSemanticValidation: true });
      import(cfg.threeUrl).then((mod) => { threeKeys = Object.keys(mod).sort(); }).catch(() => {});
    }
    monaco.languages.registerCompletionItemProvider(cfg.language, {
      triggerCharacters: ['.', '[', '"', "'", '/'],
      provideCompletionItems: (model, position) => {
        const line = model.getValueInRange({
          startLineNumber: position.lineNumber, startColumn: 1, endLineNumber: position.lineNumber,
          endColumn: position.column,
        });
        const word = model.getWordUntilPosition(position);
        const range = {
          startLineNumber: position.lineNumber, endLineNumber: position.lineNumber,
          startColumn: word.startColumn, endColumn: word.endColumn,
        };
        const K = monaco.languages.CompletionItemKind;
        const items = (labels, kind, detail, sort = '0') => labels.map((label) => ({
          label, kind, detail, insertText: label, range, sortText: sort + label,
        }));
        return { suggestions: cfg.language === 'python' ? pythonItems(line, items, K) : jsItems(line, items, K) };
      },
    });
    setStatus(textarea.value.trim() ? 'Saved' : 'No code yet');
  }

  function pythonItems(line, items, K) {
    let m;
    if (/KW\[\s*["']assets["']\s*\]\[\s*["']\w*$/.test(line)) return items(assetNames, K.File, 'shot asset');
    if (/KW\[\s*["']\w*$/.test(line)) return items(KW_KEYS, K.Field, 'KW (set by the harness)');
    if ((m = line.match(/([A-Za-z_][\w.]*)\.\w*$/))) {
      const path = m[1];
      if (BPY[path]) return items(BPY[path], K.Property, path);
      return items(BPY_MEMBERS, K.Property, 'Blender API', '9');
    }
    if (/^\s*\w*$/.test(line) || /[=(,\s]\w*$/.test(line)) {
      return items(['bpy', 'KW', 'math', 'random', 'mathutils', 'bmesh'], K.Module, 'available');
    }
    return [];
  }

  function jsItems(line, items, K) {
    if (/THREE\.\w*$/.test(line)) return items(threeKeys, K.Class, 'three.js');
    if (/\bassets\.\w*$/.test(line)) return items(assetNames, K.File, 'shot asset (URL)');
    if (/from\s+['"]three\/addons\/[\w/]*$/.test(line)) {
      return items(THREE_ADDONS, K.Module, 'three.js add-on');
    }
    if (/\{\s*[\w\s,]*$/.test(line) && /createScene\s*\(/.test(line)) return items(CTX_KEYS, K.Variable, 'createScene context');
    return [];
  }
})();
