# Chat History Microservice

The Chat History Microservice provides persistent storage and retrieval of chat conversations using PostgreSQL as the backend database. This microservice enables applications to maintain conversation history, allowing users to access previous interactions and continue conversations seamlessly. The service supports creating, retrieving, updating, and deleting chat conversations with proper user authentication and authorization.

## Table of Contents

1. [Chat History Microservice](#chat-history-microservice)
2. [Configuration Options](#configuration-options)
3. [Getting Started](#getting-started)
   - 3.1. [Prerequisite: Start PostgreSQL Database Server](#prerequisite-start-postgresql-database-server)
   - 3.2. [🚀 Start Chat History Microservice with Python (Option 1)](#-start-chat-history-microservice-with-python-option-1)
     - 3.2.1. [Install Requirements](#install-requirements)
     - 3.2.2. [Start Microservice](#start-microservice)
   - 3.3. [🚀 Start Chat History Microservice with Docker (Option 2)](#-start-chat-history-microservice-with-docker-option-2)
     - 3.3.1. [Build the Docker Image](#build-the-docker-image)
     - 3.3.2. [Run the Docker Container](#run-the-docker-container)
   - 3.4. [Verify the Chat History Microservice](#verify-the-chat-history-microservice)
     - 3.4.1. [Check Status](#check-status)
     - 3.4.2. [API Endpoints](#api-endpoints)
4. [Additional Information](#additional-information)
   - 4.1. [Project Structure](#project-structure)
   - 4.2. [Tests](#tests)
   - 4.3. [Upgrading from 3.1](#upgrading-from-31)

---

## Configuration Options

The configuration for the Chat History Microservice is specified in the [impl/microservice/.env](impl/microservice/.env) file. You can adjust these settings by modifing this dotenv file or by exporting environment variables.

| Environment Variable | Default Value | Description                                            |
|---------------------|---------|-------------------------------------------------------|
| `CHAT_HISTORY_POSTGRES_HOST`     | `127.0.0.1` | PostgreSQL host address                               |
| `CHAT_HISTORY_POSTGRES_PORT`     | `5432`    | PostgreSQL port number                                |
| `CHAT_HISTORY_POSTGRES_USER`     | `chat_history` | PostgreSQL user                                  |
| `CHAT_HISTORY_POSTGRES_PASSWORD` |           | PostgreSQL password                                   |
| `CHAT_HISTORY_DATABASE_NAME`     | `chat_history` | PostgreSQL database; the service creates its table on startup |
| `CHAT_HISTORY_USVC_PORT`        | `6120`       | (Optional) Chat History microservice port            |

## Getting started

There're 2 ways to run this microservice:
  - [via Python](#-start-chat-history-microservice-with-python-option-1)
  - [via Docker](#-start-chat-history-microservice-with-docker-option-2) **(recommended)**

### Prerequisite: Start PostgreSQL Database Server
The Chat History Microservice requires a PostgreSQL database to be operational and accessible. You can start PostgreSQL using Docker. Check out [PostgreSQL Readme](./impl/database/postgresql/README.md) for more information.

### 🚀 Start Chat History Microservice with Python (Option 1)

To start the Chat History microservice, installing python packages is required.

#### Install Requirements
To freeze the dependencies of a particular microservice, [uv](https://github.com/astral-sh/uv) project manager is utilized. So before installing the dependencies, installing uv is required.
Next, use `uv sync` to install the dependencies. This command will create a virtual environment.

```bash
pip install uv
uv sync --locked --no-cache --project impl/microservice/pyproject.toml
source impl/microservice/.venv/bin/activate
```

#### Start Microservice
```bash
python erag_chat_history_microservice.py
```

### 🚀 Start Chat History Microservice with Docker (Option 2)

#### Build the Docker Image
Navigate to the `src` directory and use the docker build command to create the image:
```bash
cd ../../
docker build -t erag/chat_history:latest -f comps/chat_history/impl/microservice/Dockerfile .
```
Please note that the building process may take a while to complete.

#### Run the Docker Container
```bash
docker run -d --name="chat-history-microservice" \
  -p 6012:6012 \
  --env-file comps/chat_history/impl/microservice/.env \
  --net=host \
  --ipc=host \
  erag/chat_history:latest
```

### Verify the Chat History Microservice

#### Check Status
```bash
curl http://localhost:6012/v1/health_check \
  -X GET \
  -H 'Content-Type: application/json'
```

#### API Endpoints

The Chat History microservice exposes several endpoints to save, get, modify and delete the histories. The authorization happens through JWT token that needs to be added to the header.

**Save a new history**

Example input:

```bash
curl -X 'POST' \
    http://localhost:6012/v1/chat_history/save \
    -H 'accept: application/json' \
    -H 'Content-Type: application/json' \
    -H 'Authorization: Bearer <jwt_token_here>' \
    -d '{
    "history": [
      {
        "question": "What is capital of France?", "answer": "test2"
      }
    ]
    }'
```

Example output:

```json
{
  "id":"687e6d6d73637d38e1d511db",
  "history_name":"Chat bzl0gdtaxt"
}
```

**Append new pair of question and answer to the history**

Example input:

```bash
curl -X 'POST' \
    http://localhost:6012/v1/chat_history/save \
    -H 'accept: application/json' \
    -H 'Content-Type: application/json' \
    -H 'Authorization: Bearer <jwt_token_here>' \
    -d '{
    "history": [
      {
        "question": "What is capital of France?", "answer": "The capital of France is Paris."
      }
    ],
    "id": "687e6d6d73637d38e1d511db"
    }'
```

Example output:

```json
{
  "id":"687e6d6d73637d38e1d511db",
  "history_name":"Chat bzl0gdtaxt"
}
```

**Get a list of all histories for the user**

Example input:

```bash
curl -X 'GET' http://localhost:6012/v1/chat_history/get \
  -H 'accept: application/json' \
  -H 'Authorization: Bearer <jwt_token_here>'
```

Example output:

```json
[
  {
    "id":"687e4c2375eaed432a03fee5",
    "history_name":"Chat xgktmzm1md"
  },
  {
    "id":"687e6d6d73637d38e1d511db",
    "history_name":"Chat bzl0gdtaxt"
  }
]
```

**Get details of the specific history for the user**

Example input:

```bash
curl -X 'GET' http://localhost:6012/v1/chat_history/get?history_id=687e6d6d73637d38e1d511db \
  -H 'accept: application/json' \
  -H 'Authorization: Bearer <jwt_token_here>'
```

Example output:

```json
{
  "_id":"687e6d6d73637d38e1d511db",
  "history":[
    {
      "question":"What is capital of France?",
      "answer":"test2"
    },
    {
      "question":"What is capital of France?",
      "answer":"The capital of France is Paris."
    }
  ],
  "user_id":"ce004cfc-3ae9-4527-ab27-59c37bfc74df",
  "history_name":"Chat bzl0gdtaxt"
}
```

**Change the name of the history**

Example input:

```bash
curl -X 'POST' http://localhost:6012/v1/chat_history/change_name \
  -H 'accept: application/json' \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <jwt_token_here>' \
  -d '{
    "history_name": "my chat conversation",
    "id": "687e6d6d73637d38e1d511db"
  }'
```

Example output:

```
no output returned. 200 returned in case of succesful change.
```

**Delete history**

Example input:

```bash
curl -X 'DELETE' http://localhost:6012/v1/chat_history/delete?history_id=687e6d6d73637d38e1d511db \
  -H 'accept: application/json' \
  -H 'Authorization: Bearer <jwt_token_here>'
```

Example output:

```
no output returned. 200 returned in case of succesful change.
```

## Additional Information

### Project Structure

The project is organized into several directories:

- `impl/`: This directory contains the implementation of the Chat History microservice, including the PostgreSQL integration and API endpoints.

- `utils/`: This directory contains utility scripts and modules used by the Chat History Microservice for database operations and data validation.

#### Tests
- `src/tests/unit/chat_history/`: Contains unit tests for the Chat History Microservice components

### Upgrading from 3.1

Release 3.1 kept conversations in FerretDB. On upgrade, the deployment copies them into the PostgreSQL table with a one-off Job that runs `python -m utils.migrate_documentdb` in this image. Conversations keep their ids and owners. Each run of the Job writes the whole old store again: for ids it holds, the old store wins; conversations only in the new table are never deleted. The old store is removed only after every conversation is found in the new table. If the Job fails, the old store stays in place, the service stays at zero replicas, and the upgrade stops with the Job's last output; fix the cause and run the upgrade again. To return to 3.1 instead, tear down the chatbot layer, install 3.1 and restore the backup taken before the upgrade: `helm rollback` cannot recreate the old store's StatefulSet and Service, which the upgrade keeps outside the release.
