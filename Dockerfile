# QQ 机器人容器镜像
#
# 构建：docker build -t qqbot .
# 运行：docker run -d --name qqbot --restart unless-stopped --env-file .env qqbot
#
# 注意：故意不把 .env 拷进镜像，凭据通过 --env-file / -e 在运行时注入，
#       避免密钥被烘焙进镜像层。

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    TZ=Asia/Shanghai

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --no-deps -r requirements.txt

COPY bot.py watchdog.py guard_a.py guard_b.py proxy_env.py config.json ./
# bot.py 依赖的这些模块也要在（否则容器里起不来）
COPY commands.py groups.py handover.py memory.py mute.py nicks.py qq_errors.py rate_limit.py local_llm.py ./

# 凭据从环境变量读：QQ_BOT_APPID / QQ_BOT_SECRET
# 进程互锁：watchdog 启动 guard_a，链路 guard_a -> bot -> guard_b -> guard_a
CMD ["python", "watchdog.py", "--start"]
