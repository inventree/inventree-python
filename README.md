[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![PyPI](https://img.shields.io/pypi/v/inventree)](https://pypi.org/project/inventree/)
![Build Status](https://github.com/inventree/inventree-python/actions/workflows/ci.yaml/badge.svg)
[![Coverage Status](https://coveralls.io/repos/github/inventree/inventree-python/badge.svg)](https://coveralls.io/github/inventree/inventree-python)
![Code Style](https://github.com/inventree/inventree-python/actions/workflows/style.yaml/badge.svg)

## InvenTree Python Interface

Python library for communication with the [InvenTree parts management system](https://github.com/inventree/inventree) using the integrated REST API.

This library provides a class-based interface for interacting with the database. Each database table is represented as a class object which provides features analogous to the REST CRUD endpoints (Create, Retrieve, Update, Destroy).

## Installation

Requires Python 3.9 or newer, and an InvenTree server with API version 206 or newer.

The InvenTree python library can be easily installed using PIP:

```
pip install inventree
```

If you need to rely on system certificates from the OS certificate store instead of the bundled certificates, use

```
pip install inventree[system-certs]
```

This allows pip and Python applications to verify TLS/SSL connections to servers whose certificates are trusted by your system, and can be helpful if you're using a custom certificate authority (CA) for your InvenTree instance's cert.

## Authentication

Connect using an API token:

```python
from inventree.api import InvenTreeAPI

api = InvenTreeAPI("https://inventree.example.com", token="my-token")
```

Or with a username and password, which are used to log in and request a token:

```python
api = InvenTreeAPI("https://inventree.example.com", username="user", password="password")
```

If your account uses multi-factor authentication, you must provide a token.

To keep credentials out of your code, set the `INVENTREE_API_HOST` and `INVENTREE_API_TOKEN` (or `INVENTREE_API_USERNAME` and `INVENTREE_API_PASSWORD`) environment variables instead, and call `InvenTreeAPI()` without arguments.

## Usage

```python
from inventree.api import InvenTreeAPI
from inventree.part import Part, PartCategory

api = InvenTreeAPI("https://inventree.example.com", token="my-token")

# Find parts
parts = Part.list(api, search="resistor")

# Create a category, then update it
category = PartCategory.create(api, {"name": "Resistors", "description": "All resistors"})
category.save({"description": "Fixed resistors"})
```

## Documentation

Refer to the [InvenTree documentation](https://docs.inventree.org/en/latest/api/python/python/)
