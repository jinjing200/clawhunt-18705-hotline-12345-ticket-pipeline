FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8

WORKDIR /app

# 纯标准库任务：构建期与运行期都不装包、不联网。
COPY app/ /app/

# 自检：解释器可用，起始工程（legacy，故意算错）能跑完可见 dev 数据。
RUN python3 --version \
 && python3 -m pipeline.cli run --input /app/data/dev --out /tmp/smoke_legacy --watermark 2026-08-19T23:59:59 \
 && head -2 /tmp/smoke_legacy/tickets.csv \
 && rm -rf /tmp/smoke_legacy
