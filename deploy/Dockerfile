# The worker function. Built from the repository root by deploy/bot.py.
FROM public.ecr.aws/lambda/python:3.12

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# /tmp is the only writable directory in Lambda.
ENV HOME=/tmp

COPY agent agent
COPY brokers brokers
COPY config config
COPY discord_bot discord_bot
COPY jobs jobs
COPY storage storage
COPY tools tools

CMD ["discord_bot.worker.handler"]
