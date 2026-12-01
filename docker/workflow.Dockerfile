FROM mcr.microsoft.com/azure-functions/python:4-python3.12
ENV AzureWebJobsScriptRoot=/home/site/wwwroot AzureFunctionsJobHost__Logging__Console__IsEnabled=true
WORKDIR /home/site/wwwroot
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements-azure.txt
COPY app ./app
COPY blueprints ./blueprints
COPY function_app.py host.json ./
