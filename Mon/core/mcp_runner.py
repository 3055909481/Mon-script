"""File-based development runs and registered-task reloads, independent of MCP and Qt."""

import ast
import hashlib
import importlib.util
import inspect
import io
import json
import math
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import CancelledError
from datetime import datetime
from pathlib import Path

from Mon.core.code_runner import capture_output
from Mon.task.exceptions import TaskDisabledException
from Mon.task.task import BaseTask, TriggerTask
from Mon.util.logger import Logger


TERMINAL_STATES = {'succeeded', 'failed', 'cancelled'}
logger = Logger.get_logger(__name__)


class _CodeResult:
    """Wrap a snippet's value so a falsy result is not read as ``run()`` failing."""

    def __init__(self, value):
        self.value = value


class CodeTask(BaseTask):
    """Run a source snippet with ``self`` bound to this task instance.

    Probing runs skip the baseline contract: reset and verification succeed
    without acting. A trailing expression's value becomes the run result.
    """

    source = ''
    filename = '<mcp:run_code>'
    get_task = None

    def reset_to_start(self):
        return True

    def verify_start_state(self):
        return True

    def run(self):
        tree = ast.parse(self.source, self.filename)
        last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) else None
        namespace = {'__name__': '__mcp_code__', 'self': self, 'get_task': self.get_task}
        exec(compile(tree, self.filename, 'exec'), namespace)
        if last is None:
            return None
        expression = ast.Expression(last.value)
        return _CodeResult(eval(compile(expression, self.filename, 'eval'), namespace))


class McpTaskRunner:
    """Run one development file or registered-task reload at a time.

    A file must define ``class Task(BaseTask)`` with ``reset_to_start()``,
    ``verify_start_state()`` and ``run()``. Hooks may assert or return False
    to reject the attempt. File runs add no tasks to the regular scheduler;
    reloads replace existing registrations through the task manager.
    """

    def __init__(self, executor, app, screenshot_service, artifact_directory='logs/mcp', prepare=None,
                 task_manager=None, retention_days=7):
        if (isinstance(retention_days, bool) or not isinstance(retention_days, (int, float))
                or not math.isfinite(retention_days) or retention_days < 0):
            raise ValueError('mcp.retention_days must be a finite nonnegative number')
        self.executor = executor
        self.app = app
        self.screenshot_service = screenshot_service
        self.artifact_directory = Path(artifact_directory).resolve()
        self.prepare = prepare
        self.task_manager = task_manager
        self._lock = threading.RLock()
        self._runs = {}
        self._active = None
        self._observation_job = None
        self._closed = False
        self.retention_days = retention_days
        self._next_cleanup = 0
        self._cleanup_artifacts()
        self.executor.enable_frame_snapshots()

    def _cleanup_artifacts(self):
        """Expire completed runs and observations, at most hourly during activity."""
        with self._lock:
            now = time.monotonic()
            if self.retention_days == 0 or now < self._next_cleanup:
                return
            self._next_cleanup = now + 3600
            cutoff = time.time() - self.retention_days * 86400
            try:
                paths = list(self.artifact_directory.iterdir())
            except FileNotFoundError:
                return
            except OSError as error:
                logger.warning(f'Could not scan MCP artifacts: {error}')
                return
            for path in paths:
                try:
                    # Only operate on framework-owned entries inside this root.
                    # In particular, never follow directory links or junctions.
                    if path.is_symlink() or path.resolve() != path:
                        continue
                    if path.name == 'observations' and path.is_dir():
                        for image in path.iterdir():
                            if (re.fullmatch(r'[0-9a-f]{32}\.png', image.name)
                                    and not image.is_symlink() and image.is_file()
                                    and image.resolve() == image
                                    and image.stat().st_mtime < cutoff):
                                try:
                                    image.unlink()
                                except OSError as error:
                                    logger.warning(f'Could not remove MCP observation {image}: {error}')
                    elif (re.fullmatch(r'[0-9a-f]{32}', path.name) and path.is_dir()
                          and path.name != self._active):
                        try:
                            record = json.loads((path / 'status.json').read_text(encoding='utf-8'))
                        except (ValueError, UnicodeError):
                            continue
                        if not isinstance(record, dict):
                            continue
                        finished = record.get('finished_at')
                        if (record.get('run_id') == path.name
                                and isinstance(record.get('state'), str)
                                and record['state'] in TERMINAL_STATES
                                and isinstance(finished, (int, float)) and not isinstance(finished, bool)
                                and math.isfinite(finished) and finished < cutoff):
                            shutil.rmtree(path)
                            self._runs.pop(path.name, None)
                except FileNotFoundError:
                    pass  # Another server sharing this directory may have removed it.
                except OSError as error:
                    logger.warning(f'Could not clean MCP artifacts {path}: {error}')

    def _save(self, record):
        path = Path(record['artifact_directory']) / 'status.json'
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(record, indent=2), encoding='utf-8')
        temporary.replace(path)

    def _phase(self, run_id, phase):
        self.executor.check_enabled()
        with self._lock:
            record = self._runs[run_id]['record']
            record['phase'] = phase
            if record['state'] != 'stopping':
                record['state'] = 'running'
            self._save(record)

    def run_task(self, file_path: str):
        """Load a current file revision and return immediately with its run ID."""
        path = Path(file_path).resolve(strict=True)
        if path.suffix.lower() != '.py' or not path.is_file():
            raise ValueError('file_path must point to a Python task file')
        source = path.read_bytes()
        return self._submit(
            lambda run_id: self._execute(run_id, path, source), f'mcp:{path.name}',
            {'operation': 'run_task', 'file_path': str(path),
             'source_sha256': hashlib.sha256(source).hexdigest(), 'phase': 'loading'})

    def run_code(self, source: str):
        """Run a Python snippet with ``self`` bound to a fresh task; return its run ID.

        Probing only: no reset or start-state verification. ``get_task(task_id)``
        returns a registered task by an ID from list_tasks.
        """
        if not isinstance(source, str) or not source.strip():
            raise ValueError('source must be nonempty Python code')
        encoded = source.encode('utf-8')

        def execute(run_id):
            directory = Path(self._runs[run_id]['record']['artifact_directory'])
            saved = directory / 'source.py'
            # Tracebacks read lines from this file, so they match the snippet.
            saved.write_bytes(encoded)
            cls = type('CodeTask', (CodeTask,), {
                'source': source, 'filename': str(saved), 'get_task': staticmethod(self._get_task)})
            return self._run_task(run_id, lambda: cls, directory)

        return self._submit(execute, 'mcp:run_code', {
            'operation': 'run_code', 'source_sha256': hashlib.sha256(encoded).hexdigest(),
            'phase': 'loading'})

    def _registered_tasks(self):
        return {f'{type(task).__module__}.{type(task).__qualname__}': task
                for task in self.executor.get_all_tasks()}

    def _get_task(self, task_id):
        task = self._registered_tasks().get(task_id)
        if task is None:
            raise KeyError(f'Unknown task ID {task_id!r}; use an ID from list_tasks')
        return task

    def _require_task_manager(self):
        if self.task_manager is None:
            raise RuntimeError('No registered task manager is available in this runtime')
        return self.task_manager

    def _describe_task(self, task):
        manager = self._require_task_manager()
        cls = type(task)
        source = manager.task_map.get(task, (None,))[0] or inspect.getsourcefile(cls)
        return {
            'task_id': f'{cls.__module__}.{cls.__qualname__}',
            'name': str(task.name),
            'file_path': str(Path(source).resolve()) if source else None,
            'kind': 'trigger' if isinstance(task, TriggerTask) else 'onetime',
            'plugin': getattr(task, 'import_namespace', None),
            'enabled': task.enabled,
        }

    def list_tasks(self):
        """Discover registered task IDs and source paths before editing code."""
        with self._lock:
            if self._closed:
                raise RuntimeError('MCP task runner is shutting down')
            self._require_task_manager()
            tasks = list(self.executor.onetime_tasks) + list(self.executor.trigger_tasks)
            return [self._describe_task(task) for task in tasks]

    def reload_tasks(self, task_ids: list[str] | None = None):
        """Reload selected registered IDs, or all tasks/plugins when omitted.

        Returns a run record immediately; get_run_status/stop_task also apply
        to reloads. Uses the normal transactional reload on the executor, with
        GUI dispatch supplied by the task manager when necessary.
        """
        manager = self._require_task_manager()
        with self._lock:
            selected = None
            if task_ids is not None:
                if not isinstance(task_ids, list) or any(not isinstance(item, str) for item in task_ids):
                    raise TypeError('task_ids must be a list of IDs from list_tasks')
                registered = self._registered_tasks()
                unknown = [task_id for task_id in task_ids if task_id not in registered]
                if unknown:
                    raise ValueError(f'Unknown task IDs: {", ".join(unknown)}; call list_tasks first')
                selected = [registered[task_id] for task_id in dict.fromkeys(task_ids)]

            def reload(run_id):
                directory = Path(self._runs[run_id]['record']['artifact_directory'])
                with (directory / 'run.log').open('a', encoding='utf-8', buffering=1) as output:
                    with capture_output(output.write):
                        self._phase(run_id, 'reloading')
                        replacements = manager._dispatch_reload(selected)
                        return [self._describe_task(task) for task in replacements]

            return self._submit(reload, 'mcp:reload_tasks', {
                'operation': 'reload_tasks', 'task_ids': task_ids, 'phase': 'reloading'})

    def _submit(self, execute, name, fields):
        """Track file runs and reloads with the same ownership and artifacts."""
        with self._lock:
            if self._closed:
                raise RuntimeError('MCP task runner is shutting down')
            if self._active is not None:
                raise RuntimeError(f'Run {self._active} is still active; wait until it has stopped')
            self._cleanup_artifacts()
            run_id = uuid.uuid4().hex
            owner = f'mcp:{run_id}'
            self.executor.acquire_exclusive(owner)
            try:
                directory = self.artifact_directory / run_id
                directory.mkdir(parents=True)
                record = {
                    'run_id': run_id, 'state': 'queued', 'created_at': time.time(),
                    'finished_at': None, 'error': None, 'result': None,
                    'artifact_directory': str(directory), 'log_path': str(directory / 'run.log'),
                    'screenshots_directory': str(Path(self.screenshot_service.screenshot_folder).resolve()),
                    **fields,
                }
                self._runs[run_id] = {'record': record, 'job': None}
                self._active = run_id
                self._save(record)
                job = self.executor.submit(
                    lambda: execute(run_id), name=name, owner=owner)
                self._runs[run_id]['job'] = job
                job.future.add_done_callback(lambda future: self._finished(run_id, owner, future))
            except BaseException:
                self._active = None
                self._runs.pop(run_id, None)
                self.executor.release_exclusive(owner)
                raise
            return dict(record)

    def _execute(self, run_id, path, source):
        directory = Path(self._runs[run_id]['record']['artifact_directory'])
        module_name = f'_ok_mcp_task_{run_id}'
        # Keep sibling imports available through run() and on_destroy(), too.
        added_path = str(path.parent) not in sys.path
        if added_path:
            sys.path.insert(0, str(path.parent))

        def load():
            spec = importlib.util.spec_from_file_location(module_name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            # Compile the bytes directly: same-size edits within a second must
            # not pick up stale .pyc files on the next attempt.
            exec(compile(source, str(path), 'exec'), module.__dict__)
            cls = getattr(module, 'Task', None)
            if (not isinstance(cls, type) or cls.__module__ != module_name
                    or not issubclass(cls, BaseTask) or issubclass(cls, TriggerTask)):
                raise TypeError('File must define class Task(BaseTask), not a TriggerTask')
            for method in ('reset_to_start', 'verify_start_state', 'run'):
                fn = getattr(cls, method, None)
                if (not callable(fn) or inspect.iscoroutinefunction(fn)
                        or inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn)):
                    raise TypeError(f'Task must implement synchronous {method}()')
            if cls.run is BaseTask.run:
                raise TypeError('Task must implement run()')
            return cls

        try:
            return self._run_task(run_id, load, directory)
        finally:
            sys.modules.pop(module_name, None)
            if added_path:
                sys.path.remove(str(path.parent))

    def _run_task(self, run_id, load, directory):
        """Load a task class, then prepare, reset, verify, run and destroy one instance."""
        task = None
        with (directory / 'run.log').open('a', encoding='utf-8', buffering=1) as output:
            with capture_output(output.write):
                try:
                    self._phase(run_id, 'loading')
                    cls = load()
                    task = cls(executor=self.executor, app=self.app)
                    task.artifact_directory = directory
                    task.after_init(executor=self.executor, scene=self.executor.scene)
                    task.post_init()
                    task._enabled = True
                    task.running = True
                    task.start_time = time.time()
                    self.executor.current_task = task
                    self._phase(run_id, 'preparing')
                    if self.prepare is not None:
                        self.prepare()
                    task.ensure_capture()
                    self.executor._prepare_task_for_run(is_trigger_task=False)
                    self._phase(run_id, 'resetting')
                    if task.reset_to_start() is False:
                        raise RuntimeError('reset_to_start() returned False')
                    self._phase(run_id, 'verifying_start')
                    verified = task.verify_start_state()
                    if verified is not None and verified is not True:
                        raise RuntimeError('verify_start_state() must assert or return True')
                    self._phase(run_id, 'running')
                    result = task.run()
                    if result is False:
                        raise RuntimeError('Task.run() returned False')
                    self.executor.check_enabled()
                    if isinstance(result, _CodeResult):
                        return repr(result.value)[:2000]
                    return None if result is None else repr(result)[:2000]
                finally:
                    if self.executor.current_task is task:
                        self.executor.current_task = None
                    if task is not None:
                        task.running = False
                        task._enabled = False
                        # Cleanup must finish before the job resolves and ownership
                        # is released, including when reset or verification failed.
                        task.on_destroy()

    def _finished(self, run_id, owner, future):
        with self._lock:
            record = self._runs[run_id]['record']
            try:
                record['result'] = future.result()
                # A reload is a transaction. If it committed while a stop was
                # requested, report that fact rather than implying a rollback.
                record['state'] = ('cancelled' if record['state'] == 'stopping'
                                   and record['operation'] != 'reload_tasks' else 'succeeded')
            except (CancelledError, TaskDisabledException):
                record['state'] = 'cancelled'
            except BaseException as error:
                record['state'] = 'failed'
                record['error'] = f'{type(error).__name__}: {error}'[:2000]
                with Path(record['log_path']).open('a', encoding='utf-8') as output:
                    traceback.print_exception(type(error), error, error.__traceback__, file=output)
            finally:
                record['finished_at'] = time.time()
                try:
                    self._save(record)
                finally:
                    self.executor.release_exclusive(owner)
                    self._active = None
                    # Completed futures can retain traceback frames and whole task
                    # instances. Keep only the small serializable status record.
                    self._runs[run_id]['job'] = None

    def runtime_log(self, lines: int = 200, level: str | None = None,
                    contains: str | None = None, file: str | None = None):
        """Read the decrypted runtime log tail without taking executor ownership.

        Reads files directly from the log directory and never submits work to
        the executor, so it is safe while a task is running.
        """
        from Mon.util import logger as logger_module

        if isinstance(lines, bool) or not isinstance(lines, int) or not 1 <= lines <= 5000:
            raise ValueError('lines must be an integer between 1 and 5000')
        if level is not None and not isinstance(level, str):
            raise ValueError('level must be a string')
        if contains is not None and not isinstance(contains, str):
            raise ValueError('contains must be a string')
        if file is not None and not isinstance(file, str):
            raise ValueError('file must be a string')

        level_key = None
        level_threshold = None
        levels = {'DEBUG': 10, 'INFO': 20, 'WARNING': 30, 'WARN': 30, 'ERROR': 40, 'CRITICAL': 50}
        if level is not None and level.strip():
            level_key = level.strip().upper()
            if level_key not in levels:
                raise ValueError('level must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL')
            level_threshold = levels[level_key]
        needle = contains.casefold() if contains else None

        base = logger_module.get_log_file_path()
        if not base:
            raise RuntimeError('File logging is not configured')
        base_path = Path(base).resolve()
        log_dir = base_path.parent
        target = (log_dir / file).resolve() if file else base_path
        if target.suffix.lower() != '.log':
            raise ValueError('Only .log files can be read')
        if target != log_dir and log_dir not in target.parents:
            raise ValueError('Log file must be inside the log directory')
        if not target.is_file():
            raise FileNotFoundError(f'Log file not found: {target}')

        stat = target.stat()
        max_bytes = 512 * 1024
        start = max(0, stat.st_size - max_bytes)
        with target.open('rb') as handle:
            handle.seek(start)
            raw = handle.read(max_bytes)
        truncated = start > 0
        text = raw.decode('utf-8', errors='replace')
        if truncated and '\n' in text:
            text = text.split('\n', 1)[1]
        level_pattern = re.compile(r'\b(DEBUG|INFO|WARNING|ERROR|CRITICAL)\b')
        matched = []
        decrypt_failures = 0
        decrypt_fn = getattr(logger_module, 'decrypt_log_line', None)
        default_decrypt = getattr(logger_module, '_DEFAULT_DECRYPT_LOG_LINE', None)
        use_checked = decrypt_fn is default_decrypt
        for raw_line in text.splitlines():
            if use_checked:
                line, failed = logger_module.decrypt_log_line_checked(raw_line)
            else:
                line, failed = decrypt_fn(raw_line), False
            if failed:
                decrypt_failures += 1
            if level_threshold is not None:
                found = level_pattern.search(line)
                if found is None or levels.get(found.group(1), 0) < level_threshold:
                    continue
            if needle is not None and needle not in line.casefold():
                continue
            matched.append(line)
        if decrypt_failures:
            logger.warning(f'runtime_log: {decrypt_failures} line(s) failed decryption')
        selected = matched[-lines:]
        return {
            'path': str(target),
            'file': target.name,
            'file_size': stat.st_size,
            'bytes_read': len(raw),
            'truncated': truncated,
            'lines_requested': lines,
            'lines_matched': len(matched),
            'lines_returned': len(selected),
            'decrypt_failures': decrypt_failures,
            'level': level_key,
            'contains': contains,
            'text': '\n'.join(selected),
        }

    def get_run_status(self, run_id: str):
        with self._lock:
            if run_id not in self._runs:
                raise ValueError(f'Unknown run_id: {run_id}')
            return dict(self._runs[run_id]['record'])

    def stop_task(self, run_id: str):
        """Request cancellation; stopping is not a terminal execution state."""
        with self._lock:
            status = self.get_run_status(run_id)
            if status['state'] not in TERMINAL_STATES:
                record = self._runs[run_id]['record']
                record['state'] = 'stopping'
                self._runs[run_id]['job'].cancel()
                self._save(record)
            return self.get_run_status(run_id)

    def screenshot(self):
        """Save a fresh idle capture, or the latest frame during execution."""
        job = None
        with self._lock:
            if self._closed:
                raise RuntimeError('MCP task runner is shutting down')
            self._cleanup_artifacts()
            if (self._active is None and self._observation_job is None and self.executor.current_job is None
                    and self.executor.current_task is None and self.executor.exclusive_owner is None):
                def capture():
                    if self.prepare is not None:
                        self.prepare()
                    self.executor._prepare_task_for_run(is_trigger_task=False)
                    if self.executor.next_frame(time_out=4) is None:
                        raise RuntimeError('Could not capture a fresh target frame')
                    return self.executor.get_frame_snapshot()

                job = self.executor.submit(capture, name='mcp:screenshot')
                self._observation_job = job
                job.future.add_done_callback(lambda _: self._observation_finished(job))
                cached = False
            else:
                cached = True
                snapshot = self.executor.get_frame_snapshot()
        if job is not None:
            # A bounded wait is just for this observation, never for a task run.
            try:
                snapshot = job.future.result(timeout=5)
            except TimeoutError:
                job.cancel()
                raise RuntimeError('Capture is still stopping; retry screenshot shortly') from None
        if snapshot is None:
            raise RuntimeError('No target frame is available yet; capture a frame in the task and retry')
        frame, captured_at = snapshot
        directory = self.artifact_directory / 'observations'
        directory.mkdir(parents=True, exist_ok=True)
        image = self.screenshot_service.to_pil_image(frame)
        path = directory / f'{uuid.uuid4().hex}.png'
        image.save(path)
        return {'path': str(path), 'captured_at': captured_at, 'cached': cached,
                'width': image.width, 'height': image.height}

    def _screenshot_dir(self) -> Path:
        folder = getattr(self.screenshot_service, 'screenshot_folder', None)
        if not folder:
            raise RuntimeError('Screenshot directory is not configured')
        return Path(folder).resolve()

    def list_screenshots(self, limit: int = 30, contains: str | None = None,
                         subdir: str | None = None) -> dict:
        """List saved diagnostic/error screenshots newest-first without taking executor ownership."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ValueError('limit must be an integer between 1 and 200')
        if contains is not None and not isinstance(contains, str):
            raise ValueError('contains must be a string')
        if subdir is not None and not isinstance(subdir, str):
            raise ValueError('subdir must be a string')

        root = self._screenshot_dir()
        search_root = (root / subdir).resolve() if subdir else root
        if search_root != root and root not in search_root.parents:
            raise ValueError('subdir must be inside the screenshot directory')

        allowed_ext = {'.png', '.jpg', '.jpeg', '.webp'}
        needle = contains.casefold() if contains else None
        entries = []
        if search_root.is_dir():
            for path in search_root.rglob('*'):
                if path.is_symlink() or not path.is_file() or path.suffix.lower() not in allowed_ext:
                    continue
                try:
                    resolved = path.resolve()
                except OSError:
                    continue
                if root not in resolved.parents:
                    continue
                rel_posix = path.relative_to(root).as_posix()
                if needle is not None and needle not in rel_posix.casefold():
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                entries.append((st.st_mtime, st.st_size, rel_posix, path))

        entries.sort(key=lambda item: item[0], reverse=True)
        selected = entries[:limit]
        return {
            'directory': str(root),
            'subdir': subdir,
            'contains': contains,
            'total_matched': len(entries),
            'returned': len(selected),
            'files': [
                {
                    'file': rel_posix,
                    'path': str(path),
                    'size': size,
                    'modified_at': datetime.fromtimestamp(mtime).isoformat(timespec='seconds'),
                }
                for mtime, size, rel_posix, path in selected
            ],
        }

    def read_screenshot(self, file: str, max_width: int = 1280,
                        format: str = 'jpeg', quality: int = 85) -> tuple[bytes, str]:
        """Read a saved screenshot inside the screenshot directory and return ``(bytes, format)``."""
        if not isinstance(file, str) or not file.strip():
            raise ValueError('file must be a nonempty string')
        if not isinstance(max_width, int) or isinstance(max_width, bool) or not 0 <= max_width <= 4096:
            raise ValueError('max_width must be an integer between 0 and 4096')
        if not isinstance(quality, int) or isinstance(quality, bool) or not 10 <= quality <= 95:
            raise ValueError('quality must be an integer between 10 and 95')
        fmt_raw = str(format or 'jpeg').strip().lower()
        if fmt_raw in ('jpeg', 'jpg'):
            fmt = 'jpeg'
        elif fmt_raw == 'png':
            fmt = 'png'
        else:
            raise ValueError("format must be 'jpeg' or 'png'")

        root = self._screenshot_dir()
        target = (root / file).resolve()
        if root not in target.parents:
            raise ValueError('file must be inside the screenshot directory')
        if target.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}:
            raise ValueError('Only image files (.png, .jpg, .jpeg, .webp) can be read')
        if not target.is_file():
            raise FileNotFoundError(f'Screenshot not found: {target}')
        if target.stat().st_size > 32 * 1024 * 1024:
            raise ValueError('Screenshot file exceeds 32 MB limit')

        from PIL import Image as PILImage, UnidentifiedImageError
        last_err = None
        for attempt in range(2):
            try:
                with PILImage.open(target) as img:
                    if max_width > 0 and max(img.width, img.height) > max_width:
                        scale = max_width / float(max(img.width, img.height))
                        new_w = max(1, round(img.width * scale))
                        new_h = max(1, round(img.height * scale))
                        img = img.resize((new_w, new_h), PILImage.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    if fmt == 'jpeg':
                        if img.mode != 'RGB':
                            img = img.convert('RGB')
                        img.save(buf, format='JPEG', quality=quality, optimize=True)
                    else:
                        img.save(buf, format='PNG', compress_level=6)
                    return buf.getvalue(), fmt
            except (UnidentifiedImageError, OSError) as err:
                last_err = err
                if attempt == 0:
                    time.sleep(0.1)
                    continue
                raise
        raise last_err

    def _observation_finished(self, job):
        with self._lock:
            if self._observation_job is job:
                self._observation_job = None

    def close(self):
        with self._lock:
            self._closed = True
            if self._active is not None:
                self.stop_task(self._active)
            if self._observation_job is not None:
                self._observation_job.cancel()
