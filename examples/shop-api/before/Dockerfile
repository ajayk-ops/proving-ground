FROM python:latest

WORKDIR /app
COPY . .

RUN apt-get update && apt-get install -y curl vim
RUN pip install --upgrade pip
RUN chmod -R 777 /app

EXPOSE 8080
CMD python -m shop_api
