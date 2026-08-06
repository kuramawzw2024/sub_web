from flask import Flask, render_template, request, jsonify, send_from_directory
import os
import subprocess
import threading
import time
import json
import shutil
from pathlib import Path

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TASKS_DIR = os.path.join(SCRIPT_DIR, 'tasks')

# In-memory registry: task_id -> { 'process': Popen|None, 'thread': Thread }
_active_processes = {}
_lock = threading.Lock()

os.makedirs(TASKS_DIR, exist_ok=True)


# ── helpers ──────────────────────────────────────────────────────────────

def _task_dir(task_id: str) -> str:
    return os.path.join(TASKS_DIR, task_id)


def _meta_path(task_id: str) -> str:
    return os.path.join(_task_dir(task_id), 'meta.json')


def _log_path(task_id: str) -> str:
    return os.path.join(_task_dir(task_id), 'output.log')


def _read_meta(task_id: str) -> dict | None:
    path = _meta_path(task_id)
    if not os.path.exists(path):
        return None
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def _write_meta(task_id: str, meta: dict):
    with open(_meta_path(task_id), 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)


def _append_log(task_id: str, text: str):
    with open(_log_path(task_id), 'a', encoding='utf-8') as f:
        f.write(text + '\n')


def _now_str() -> str:
    return time.strftime('%Y-%m-%d %H:%M:%S')


# ── startup: recover tasks from disk ────────────────────────────────────

def _recover_tasks():
    """On startup, mark any task that was 'running' as 'interrupted' since the
    subprocess no longer exists after server restart."""
    if not os.path.exists(TASKS_DIR):
        return
    for name in os.listdir(TASKS_DIR):
        d = os.path.join(TASKS_DIR, name)
        if not os.path.isdir(d):
            continue
        meta = _read_meta(name)
        if meta and meta.get('status') == 'running':
            meta['status'] = 'interrupted'
            meta['finished_at'] = _now_str()
            meta['message'] = '服务器重启，进程已丢失'
            _write_meta(name, meta)


_recover_tasks()


# ── routes ───────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/download/<path:filepath>')
def download_file(filepath):
    """Serve a file under SCRIPT_DIR for direct download (wget-compatible)."""
    base = Path(SCRIPT_DIR).resolve()
    target = (base / filepath).resolve()
    # 路径穿越防护：确保解析后的路径仍在 SCRIPT_DIR 内
    try:
        target.relative_to(base)
    except ValueError:
        return jsonify({'success': False, 'error': '非法路径'}), 403
    if not target.is_file():
        return jsonify({'success': False, 'error': '文件不存在'}), 404
    return send_from_directory(str(base), filepath, as_attachment=True)


@app.route('/api/browse', methods=['POST'])
def browse():
    data = request.json
    current_path = data.get('path', '')
    if not current_path:
        current_path = os.getcwd()
    try:
        path = Path(current_path)
        if not path.exists() or not path.is_dir():
            return jsonify({'success': False, 'error': '路径不存在或不是目录'}), 400
        base = Path(SCRIPT_DIR).resolve()
        items = []
        for d in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            item = {
                'name': d.name,
                'path': str(d.resolve()).replace('\\', '/'),
                'is_dir': d.is_dir()
            }
            # 为 SCRIPT_DIR 内的文件生成下载 URL
            if not d.is_dir():
                try:
                    rel = d.resolve().relative_to(base)
                    item['download_url'] = '/download/' + rel.as_posix()
                except ValueError:
                    pass
            items.append(item)
        current_resolved = path.resolve()
        parent_resolved = current_resolved.parent
        parent_path = None
        if str(parent_resolved) != str(current_resolved) and parent_resolved.exists():
            parent_path = str(parent_resolved).replace('\\', '/')
        return jsonify({
            'success': True,
            'current_path': str(current_resolved).replace('\\', '/'),
            'parent_path': parent_path,
            'items': items
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/llm_models', methods=['GET'])
def get_llm_models():
    """Read available LLM models from llm_model.conf."""
    try:
        conf_path = os.path.join(SCRIPT_DIR, 'llm_model.conf')
        if not os.path.exists(conf_path):
            return jsonify({'success': True, 'models': []})
        with open(conf_path, 'r', encoding='utf-8') as f:
            models = [line.strip() for line in f if line.strip()]
        return jsonify({'success': True, 'models': models})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ── task list / detail ──────────────────────────────────────────────────

@app.route('/api/tasks', methods=['GET'])
def list_tasks():
    """Return all tasks (newest first) from disk."""
    tasks = []
    if os.path.exists(TASKS_DIR):
        for name in os.listdir(TASKS_DIR):
            if not os.path.isdir(os.path.join(TASKS_DIR, name)):
                continue
            meta = _read_meta(name)
            if meta:
                tasks.append(meta)
    tasks.sort(key=lambda t: t.get('created_at', ''), reverse=True)
    return jsonify({'success': True, 'tasks': tasks})


@app.route('/api/tasks/<task_id>/log', methods=['GET'])
def get_task_log(task_id):
    """Return the full log content of a task."""
    log_file = _log_path(task_id)
    if not os.path.exists(log_file):
        return jsonify({'success': False, 'error': '日志文件不存在'}), 404
    with open(log_file, 'r', encoding='utf-8') as f:
        content = f.read()
    return jsonify({'success': True, 'log': content})


# ── create task ─────────────────────────────────────────────────────────

@app.route('/api/run', methods=['POST'])
def run_script():
    from urllib.parse import urlparse

    data = request.json
    file_path = data.get('file_path', '')
    llm_model = data.get('llm_model', '')
    local_oss = (data.get('local_oss') or '').strip()
    if not file_path:
        return jsonify({'success': False, 'error': '未选择文件'}), 400
    if not os.path.exists(file_path):
        return jsonify({'success': False, 'error': '文件不存在'}), 400

    # 校验 local_oss：非空时必须是有效的 http/https 地址
    if local_oss:
        parsed = urlparse(local_oss)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            return jsonify({'success': False, 'error': 'Local OSS 地址无效，需为 http:// 或 https:// 开头'}), 400

    bat_path = os.path.join(SCRIPT_DIR, 'process_video.bat')
    if not os.path.exists(bat_path):
        return jsonify({'success': False, 'error': f'找不到脚本: {bat_path}'}), 400

    task_id = str(int(time.time() * 1000))
    video_name = os.path.basename(file_path)

    # Build command
    cmd = ['cmd', '/c', bat_path]
    if llm_model:
        cmd.extend(['--llm_model', llm_model])
    if local_oss:
        cmd.extend(['--local-oss', local_oss])
    cmd.append(file_path)

    # Create task directory and metadata
    os.makedirs(_task_dir(task_id), exist_ok=True)
    meta = {
        'task_id': task_id,
        'file_path': file_path,
        'file_dir': os.path.dirname(file_path),
        'video_name': video_name,
        'llm_model': llm_model,
        'local_oss': local_oss,
        'status': 'running',
        'created_at': _now_str(),
        'finished_at': None,
        'exit_code': None,
        'message': None,
    }
    _write_meta(task_id, meta)

    # Write initial log lines
    _append_log(task_id, f'[INFO] 开始执行脚本... {_now_str()}')
    _append_log(task_id, f'[INFO] 脚本路径: {bat_path}')
    _append_log(task_id, f'[INFO] 目标文件: {file_path}')
    if llm_model:
        _append_log(task_id, f'[INFO] LLM 模型: {llm_model}')
    if local_oss:
        _append_log(task_id, f'[INFO] Local OSS: {local_oss}')
    _append_log(task_id, '-' * 50)

    def run_bat():
        proc = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=SCRIPT_DIR,
                text=True,
                bufsize=1,
                encoding='utf-8',
                errors='replace'
            )
            with _lock:
                _active_processes[task_id] = {'process': proc, 'killed': threading.Event()}

            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    _append_log(task_id, line)

            proc.wait()
            exit_code = proc.returncode
            _append_log(task_id, '-' * 50)
            _append_log(task_id, f'[INFO] 脚本执行完成，退出码: {exit_code}  {_now_str()}')

            # Check if the task was killed externally; if so, skip status update
            with _lock:
                entry = _active_processes.get(task_id)
                was_killed = entry['killed'].is_set() if entry else False

            if not was_killed:
                meta['status'] = 'success' if exit_code == 0 else 'failed'
                meta['exit_code'] = exit_code
                meta['finished_at'] = _now_str()
                _write_meta(task_id, meta)

        except Exception as e:
            _append_log(task_id, f'[ERROR] 执行出错: {str(e)}  {_now_str()}')
            with _lock:
                entry = _active_processes.get(task_id)
                was_killed = entry['killed'].is_set() if entry else False
            if not was_killed:
                meta['status'] = 'failed'
                meta['finished_at'] = _now_str()
                meta['message'] = str(e)
                _write_meta(task_id, meta)
        finally:
            with _lock:
                _active_processes.pop(task_id, None)

    thread = threading.Thread(target=run_bat, daemon=True)
    thread.start()
    return jsonify({'success': True, 'task_id': task_id})


# ── kill task ───────────────────────────────────────────────────────────

@app.route('/api/tasks/<task_id>/kill', methods=['POST'])
def kill_task(task_id):
    with _lock:
        entry = _active_processes.get(task_id)
    if not entry or not entry.get('process'):
        # Already finished or not tracked
        meta = _read_meta(task_id)
        if meta and meta['status'] == 'running':
            meta['status'] = 'killed'
            meta['finished_at'] = _now_str()
            meta['message'] = '进程不存在，已标记为已终止'
            _write_meta(task_id, meta)
        return jsonify({'success': True, 'message': '进程已不存在'})

    proc = entry['process']
    entry['killed'].set()
    try:
        # On Windows, kill the entire process tree
        subprocess.run(
            ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass

    meta = _read_meta(task_id)
    if meta:
        meta['status'] = 'killed'
        meta['finished_at'] = _now_str()
        meta['message'] = '用户手动终止'
        _write_meta(task_id, meta)

    _append_log(task_id, f'[WARN] 任务已被用户终止  {_now_str()}')
    return jsonify({'success': True, 'message': '已终止'})


# ── delete task ─────────────────────────────────────────────────────────

@app.route('/api/tasks/<task_id>', methods=['DELETE'])
def delete_task(task_id):
    # Kill if still running
    with _lock:
        entry = _active_processes.get(task_id)
    if entry and entry.get('process'):
        proc = entry['process']
        try:
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
        except Exception:
            pass

    # Remove files
    task_dir = _task_dir(task_id)
    if os.path.exists(task_dir):
        shutil.rmtree(task_dir, ignore_errors=True)

    with _lock:
        _active_processes.pop(task_id, None)

    return jsonify({'success': True})


# ── main ────────────────────────────────────────────────────────────────

import argparse

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=' Web 应用')
    parser.add_argument('--port', type=int, default=8282, help='Web 服务端口 (默认: 8282)')
    args = parser.parse_args()
    port = args.port

    print('=' * 50)
    print('   Web 应用')
    print('=' * 50)
    print(f'  端口: {port}')
    print(f'  请在浏览器中访问: http://127.0.0.1:{port}')
    print(f'  任务数据目录: {TASKS_DIR}')
    print('  按 Ctrl+C 退出')
    print('=' * 50)
    app.run(host='127.0.0.1', port=port, debug=False, threaded=True)
