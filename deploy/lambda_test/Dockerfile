FROM public.ecr.aws/lambda/python:3.12

RUN pip install --no-cache-dir cursor-sdk==1.7.0 requests yfinance

# /tmp is the only writable directory in Lambda.
ENV HOME=/tmp

COPY handler.py ${LAMBDA_TASK_ROOT}/
CMD ["handler.handler"]
