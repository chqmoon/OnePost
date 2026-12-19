#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OnePost 远程部署助手（SSH 分阶段部署，逐步验证）

连接信息全部从环境变量读取，代码中不含任何主机地址或凭据。

用法：
  1) 设置环境变量（示例，按你的实际环境填写）：
     export ONPOST_HOST=<你的主机地址>
     export ONPOST_PORT=22
     export ONPOST_USER=<你的用户名>
     export ONPOST_PASS=<你的密码>
     export ONPOST_DOCKER=docker                 # 远端 docker 命令路径
     export ONPOST_BASE=<远端项目目录>            # 例如 /opt/onepost

  2) 运行：
     python deploy_remote.py probe     # 只读探查
     python deploy_remote.py net       # 容器内 pip 源连通性测试
     python deploy_remote.py upload    # 上传源码
     python deploy_remote.py build     # 构建镜像
     python deploy_remote.py run       # 启动容器
     python deploy_remote.py verify    # 等待 healthy
     python deploy_remote.py all       # 全流程

生产环境中的密码建议用密钥认证，避免明文环境变量。
"""
import os, sys, time
import paramiko

HOST = os.getenv("ONPOST_HOST", "")
PORT = int(os.getenv("ONPOST_PORT", "22"))
USER = os.getenv("ONPOST_USER", "")
PASS = os.getenv("ONPOST_PASS", "")
DOCKER = os.getenv("ONPOST_DOCKER", "docker")
BASE = os.getenv("ONPOST_BASE", "")
LOCAL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # OnePost/


def _require_env():
    missing = [k for k, v in (("ONPOST_HOST", HOST), ("ONPOST_USER", USER),
                              ("ONPOST_BASE", BASE)) if not v]
    if missing:
        sys.exit("缺少环境变量: " + ", ".join(missing))


def conn():
    missing = [k for k, v in (("ONPOST_HOST", HOST), ("ONPOST_USER", USER)) if not v]
    if missing:
        sys.exit("缺少环境变量: " + ", ".join(missing))
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kwargs = dict(hostname=HOST, port=PORT, username=USER, timeout=20)
    if PASS:
        kwargs["password"] = PASS
        kwargs["look_for_keys"] = False
        kwargs["allow_agent"] = False
    c.connect(**kwargs)
    return c


def sh(c, cmd, timeout=300, sudo=False):
    if sudo:
        if not PASS:
            sys.exit("sudo 需要 ONPOST_PASS")
        cmd = f"echo '{PASS}' | sudo -S -p '' bash -c {_q(cmd)}"
    stdin, stdout, stderr = c.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode(errors="replace")
    err = stderr.read().decode(errors="replace")
    rc = stdout.channel.recv_exit_status()
    return rc, out, err


def _q(s):
    return "'" + s.replace("'", "'\\''") + "'"


def show(title, rc, out, err):
    print(f"\n--- {title} (rc={rc}) ---")
    if out.strip():
        print(out.rstrip())
    if err.strip() and "sudo]" not in err:
        print("[stderr]", err.rstrip())


def do_probe():
    _require_env()
    c = conn()
    print("SSH 连接成功")
    steps = [
        ("身份", "whoami; id | head -1", False),
        ("系统", "uname -a | head -1", False),
        ("Docker 版本", f"{DOCKER} --version", False),
        ("Compose 版本", f"{DOCKER} compose version", False),
        ("Docker 状态", f"{DOCKER} info --format '{{{{.ServerVersion}}}} / root={{{{.DockerRootDir}}}}' 2>&1 | head -3", False),
        ("现有容器", f"{DOCKER} ps -a --format 'table {{{{.Names}}}}\\t{{{{.Image}}}}\\t{{{{.Ports}}}}\\t{{{{.Status}}}}' 2>&1 | head -20", False),
        ("端口 8188", "netstat -tln 2>/dev/null | grep ':8188 ' || echo '(8188 空闲)'", False),
        ("目标目录", f"ls -ld {BASE} 2>/dev/null || echo '(项目目录尚不存在)'", False),
    ]
    for title, cmd, sudo in steps:
        rc, out, err = sh(c, cmd, sudo=sudo)
        show(title, rc, out, err)
    c.close()


def do_net():
    """只读网络探测：在临时容器里逐个测 pip 源连通性（测完 --rm 自动删）"""
    c = conn()
    print("== 容器内 pip 源连通性测试（临时容器，测完即删）==")
    for name, idx in [("默认pypi", "https://pypi.org/simple")]:
        cmd = (f"{DOCKER} run --rm python:3.11-slim "
               f"sh -c 'pip download --no-deps --dest /tmp -i {idx} fastapi >/dev/null 2>&1 "
               f"&& echo {name}_OK || echo {name}_FAIL'")
        rc, out, err = sh(c, cmd, timeout=120)
        print(f"  {name:10s}: {out.strip() or '(no output)'}  rc={rc}")
    c.close()


def _tar_src():
    """把 OnePost 源码打成内存 tar.gz（含 Dockerfile / compose / backend / frontend）"""
    import io, tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name in ["Dockerfile", "docker-compose.yml"]:
            tf.add(os.path.join(LOCAL, name), arcname=name)
        for sub in ["backend", "frontend"]:
            d = os.path.join(LOCAL, sub)
            for f in os.listdir(d):
                if os.path.isfile(os.path.join(d, f)) and not f.startswith("."):
                    tf.add(os.path.join(d, f), arcname=f"{sub}/{f}")
    return buf.getvalue()


def do_upload():
    import base64
    _require_env()
    c = conn()
    print("== 1) 建目录 ==")
    rc, out, err = sh(c, f"mkdir -p {BASE}/uploads {BASE}/results && chmod 755 {BASE} {BASE}/uploads {BASE}/results && ls -ld {BASE} {BASE}/uploads {BASE}/results")
    show("建目录", rc, out, err)
    if rc != 0:
        sys.exit("建目录失败")

    print("\n== 2) 上传源码 tar.gz (exec + base64) ==")
    blob = _tar_src()
    b64 = base64.b64encode(blob).decode()
    chunk = 60000
    parts = [b64[i:i + chunk] for i in range(0, len(b64), chunk)]
    sh(c, f"rm -f {BASE}/src.tar.gz.b64")
    for i, p in enumerate(parts):
        rc, out, err = sh(c, f"printf '%s' '{p}' >> {BASE}/src.tar.gz.b64")
        if rc != 0:
            sys.exit(f"base64 分块 {i} 写入失败: {err}")
    rc, out, err = sh(c, f"base64 -d {BASE}/src.tar.gz.b64 > {BASE}/src.tar.gz && tar -xzf {BASE}/src.tar.gz -C {BASE} && rm -f {BASE}/src.tar.gz.b64 && echo '解压完成' && find {BASE} -maxdepth 2 -type f | sort")
    show("解码+解压", rc, out, err)
    if rc != 0 or "解压完成" not in out:
        sys.exit("上传/解压失败")
    c.close()
    print(f"\n✅ 源码已上传至 {BASE}（{len(blob) // 1024} KB）")


def do_build():
    _require_env()
    c = conn()
    print("== 构建镜像 onepost:0.1.0 ==")
    rc, out, err = sh(c, f"cd {BASE} && {DOCKER} build --no-cache -t onepost:0.1.0 . 2>&1 | tail -30", timeout=600)
    show("docker build", rc, out, err)
    if rc != 0:
        sys.exit("build 失败")
    rc, out, err = sh(c, f"{DOCKER} images onepost:0.1.0 --format '{{{{.Repository}}}}:{{{{.Tag}}}} {{{{.Size}}}}'")
    show("镜像确认", rc, out, err)
    c.close()


def do_run():
    _require_env()
    c = conn()
    print("== 启动容器 ==")
    # 幂等：先停删同名容器（仅 onepost，不碰其它容器）
    sh(c, f"{DOCKER} rm -f onepost 2>/dev/null")
    rc, out, err = sh(c, f"cd {BASE} && {DOCKER} compose up -d 2>&1", timeout=180)
    show("compose up", rc, out, err)
    if rc != 0:
        sys.exit("启动失败")
    c.close()


def do_verify():
    _require_env()
    c = conn()
    print("== 等待服务 healthy（最多 60s）==")
    ok = False
    for i in range(20):
        rc, out, err = sh(c, f"{DOCKER} ps --filter name=onepost --format '{{{{.Status}}}}'")
        status = out.strip()
        if "healthy" in status:
            ok = True
            break
        if "Exited" in status:
            print("容器已退出，日志：")
            rc2, o2, _ = sh(c, f"{DOCKER} logs onepost 2>&1 | tail -20")
            print(o2)
            break
        time.sleep(3)
        print(f"  [{i + 1}] {status or '(starting)'}")
    rc, out, err = sh(c, f"{DOCKER} ps --filter name=onepost --format 'table {{{{.Names}}}}\\t{{{{.Status}}}}\\t{{{{.Ports}}}}'")
    show("容器状态", rc, out, err)
    rc, out, err = sh(c, f"{DOCKER} logs onepost 2>&1 | tail -8")
    show("最近日志", rc, out, err)
    c.close()
    if not ok:
        sys.exit("服务未达 healthy")
    print("\n✅ OnePost 服务已就绪")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "probe"
    if mode == "probe":
        do_probe()
    elif mode == "net":
        do_net()
    elif mode == "upload":
        do_upload()
    elif mode == "build":
        do_build()
    elif mode == "run":
        do_run()
    elif mode == "verify":
        do_verify()
    elif mode == "all":
        do_upload(); do_build(); do_run(); do_verify()
    else:
        print("未知模式:", mode)
