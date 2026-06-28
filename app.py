from flask import Flask, render_template, request, jsonify, Response
import os
import subprocess
import threading
import queue
import time
from pathlib import Path

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024

log_queues = {}
process_running = False
current_process = None


@app.route('/')
def index():
    return render_template('index.html')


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
        items = []
        for d in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            items.append({
                'name': d.name,
                'path': str(d.resolve()).replace('\\', '/'),
                'is_dir': d.is_dir()
            })
        # 计算父目录路径，根目录时 parent_path 为 None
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
        script_dir = os.path.dirname(os.path.abspath(__file__))
        conf_path = os.path.join(script_dir, 'llm_model.conf')
        if not os.path.exists(conf_path):
            return jsonify({'success': True, 'models': []})
        with open(conf_path, 'r', encoding='utf-8') as f:
            models = [line.strip() for line in f if line.strip()]
        return jsonify({'success': True, 'models': models})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/run', methods=['POST'])
def run_script():
    global process_running, current_process, log_queues
    data = request.json
    file_path = data.get('file_path', '')
    llm_model = data.get('llm_model', '')
    if not file_path:
        return jsonify({'success': False, 'error': '未选择文件'}), 400
    if not os.path.exists(file_path):
        return jsonify({'success': False, 'error': '文件不存在'}), 400
    if process_running:
        return jsonify({'success': False, 'error': '已有任务正在运行'}), 400

    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        bat_path = os.path.join(script_dir, 'process_video.bat')
        if not os.path.exists(bat_path):
            return jsonify({'success': False, 'error': f'找不到脚本: {bat_path}'}), 400

        session_id = str(int(time.time() * 1000))
        log_queue = queue.Queue()
        log_queues[session_id] = log_queue
        process_running = True

        def run_bat():
            global process_running, current_process
            try:
                log_queue.put(f'[INFO] 开始执行脚本...')
                log_queue.put(f'[INFO] 脚本路径: {bat_path}')
                log_queue.put(f'[INFO] 目标文件: {file_path}')
                if llm_model:
                    log_queue.put(f'[INFO] LLM 模型: {llm_model}')
                log_queue.put('-' * 50)

                cmd = ['cmd', '/c', bat_path]
                if llm_model:
                    cmd.extend(['--llm_model', llm_model])
                cmd.append(file_path)

                current_process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    cwd=script_dir,
                    text=True,
                    bufsize=1,
                    encoding='utf-8',
                    errors='replace'
                )

                for line in current_process.stdout:
                    line = line.rstrip()
                    if line:
                        log_queue.put(line)

                current_process.wait()
                log_queue.put('-' * 50)
                log_queue.put(f'[INFO] 脚本执行完成，退出码: {current_process.returncode}')
            except Exception as e:
                log_queue.put(f'[ERROR] 执行出错: {str(e)}')
            finally:
                log_queue.put('[DONE]')
                process_running = False
                current_process = None

        thread = threading.Thread(target=run_bat, daemon=True)
        thread.start()
        return jsonify({'success': True, 'session_id': session_id})
    except Exception as e:
        process_running = False
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/logs/<session_id>')
def get_logs(session_id):
    log_queue = log_queues.get(session_id)

    def generate():
        if not log_queue:
            yield 'data: [ERROR] 会话不存在\n\n'
            return
        while True:
            try:
                line = log_queue.get(timeout=0.5)
                if line == '[DONE]':
                    yield 'data: __DONE__\n\n'
                    break
                safe_line = line.replace('\n', ' ').replace('\r', '')
                yield f'data: {safe_line}\n\n'
            except queue.Empty:
                if not process_running and log_queue.empty():
                    yield 'data: __DONE__\n\n'
                    break
                yield 'data: \n\n'

    return Response(generate(), mimetype='text/event-stream')


@app.route('/api/stop', methods=['POST'])
def stop_script():
    global current_process, process_running
    if current_process:
        try:
            current_process.terminate()
            process_running = False
            return jsonify({'success': True, 'message': '已停止'})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
    return jsonify({'success': True, 'message': '没有运行中的任务'})

import argparse

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='视频字幕生成 Web 应用')
    parser.add_argument('--port', type=int, default=8282, help='Web 服务端口 (默认: 8282)')
    args = parser.parse_args()
    port = args.port

    print('=' * 50)
    print('  视频字幕生成 Web 应用')
    print('=' * 50)
    print(f'  端口: {port}')
    print(f'  请在浏览器中访问: http://127.0.0.1:{port}')
    print('  按 Ctrl+C 退出')
    print('=' * 50)
    app.run(host='127.0.0.1', port=port, debug=False, threaded=True)