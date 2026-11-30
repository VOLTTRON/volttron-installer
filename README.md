# VOLTTRON NiceGUI Installer & Management Suite

Eclipse VOLTTRON™ (VOLTTRON/volttron) is an open source platform for distributed sensing and control. The platform provides services for collecting and storing data from buildings and devices and provides an environment for developing applications which interact with that data.

[![Eclipse VOLTTRON™](https://img.shields.io/badge/Eclips%20VOLTTRON--red.svg)](https://volttron.readthedocs.io/en/latest/)
![Python 3.10](https://img.shields.io/badge/python-3.10-blue.svg)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)
[![pypi version](https://img.shields.io/pypi/v/volttron.svg)](https://pypi.org/project/volttron/)

## Installation

This is the NiceGUI installer, which replaces the legacy Reflex app on this branch.
It supports new deployments of modular VOLTTRON only.
The old Reflex installer inventory is not migrated automatically. Keep a copy of it
when switching installers. To register a running modular ZeroMQ platform without
redeploying it, use **Import Existing Platform**.

It is recommended to use a virtual environment for installing this application.

```shell
python -m venv env
source env/bin/activate
```

From a checkout of the NiceGUI installer, install the package and its dependencies.
The BACnet stack is pinned to tested commits in the official Eclipse VOLTTRON
repositories:

```bash
pip install .
```

Or install in editable mode for local development:

```bash
pip install -e .
```

The Ansible collection for platform deployments must be installed separately (it is a Galaxy collection, not a pip package):

```bash
ansible-galaxy collection install -f git+https://github.com/riley206-pnnl/volttron-ansible.git,be84b7b71f95cc904e0c002893913b956ec01f4d
```

### Quick Start

1. Start the web interface:
   ```bash
   volttron-installer
   ```
   The interface will be available at `http://localhost:8080` (or `http://<your-server-ip>:8080`).

   Available options:
   ```
   volttron-installer --help

   --host HOST              Bind address (default: 0.0.0.0)
   --port PORT              Port to listen on (default: 8080)
   --ssl-cert PATH          PEM certificate file for HTTPS
   --ssl-key PATH           PEM private key file for HTTPS
   --ssl-key-password PW    Password for encrypted private key
   --storage-secret SECRET  NiceGUI session storage secret
   --data-dir PATH          Directory for runtime data (instances, Ansible configs)
   --show / --no-show       Open a browser on startup (default: no-show)
   ```

2. Create a new platform deployment through the UI and fill in the target host details.

3. Deploy the platform — the installer will use Ansible to create a virtual environment, install modular VOLTTRON packages, and configure a systemd service on the target host.

4. Manage agents, view logs, and configure historians from the instance management pages.

### Optional HTTPS

HTTP is used by default. To start the installer with HTTPS, provide a PEM-encoded certificate and private key via CLI flags:

```bash
volttron-installer --ssl-cert /path/to/domain.crt --ssl-key /path/to/domain.key
```

Or via environment variables (back-compatible with earlier installs):

```bash
export VOLTTRON_INSTALLER_SSL_CERTFILE=/path/to/domain.crt
export VOLTTRON_INSTALLER_SSL_KEYFILE=/path/to/domain.key
volttron-installer
```

For an encrypted private key, pass the password with `--ssl-key-password` or set `VOLTTRON_INSTALLER_SSL_KEYFILE_PASSWORD`.

To generate a self-signed certificate for testing:

```bash
openssl req -x509 -newkey rsa:4096 -keyout server.key -out server.crt -sha256 -days 365 -nodes -subj "/CN=localhost"
```

When HTTPS is enabled, the interface is available at `https://localhost:8080`. Both certificate and key variables are required; otherwise startup fails with a clear error.

## Ansible Deployments

New platform deployments require a `volttron.deployment` Ansible collection that accepts
sectioned host YAML and provides the `install_sectioned_platform` playbook. The installer
prefers a sibling `../volttron-ansible` checkout for local development and otherwise uses
the pinned collection commit shown above, not the moving `develop` branch. To override
either source, select a compatible checkout or Git ref in **Advanced Settings**.

For fresh standalone installs, the installer renders neither a `[federation]` section
nor legacy federation flags. Older VOLTTRON runtimes can write their own legacy defaults
back at startup; `enable-federation = False` still means federation is off. The Ansible
role writes individual INI options; it does not migrate an existing platform's federation
configuration. Use a fresh VOLTTRON_HOME for new deployments.

The target host must have Python 3.10+, `python3-venv`, pip, git, and systemd available. The Ansible flow:

- Creates a virtual environment on the target host
- Installs the modular VOLTTRON packages
- Writes the platform configuration
- Installs and enables a systemd service
- Configures the web user and VUI REST API when web is enabled
- Starts the platform through systemd

Local deployments need passwordless sudo or a sudo password in Advanced Settings. Remote
deployments use key-based SSH and non-interactive sudo. If needed, the installer can use
temporary credentials to set these up on the remote target. Passwords are not saved.

Generated inventory and config files are written under `ansible_deployments/` and are local runtime data.

## SSH Management

On **New Platform**, select **Remote** and enter the host, SSH username, port, and private
key path. Use **Test SSH Connection** to check host trust, key login, and non-interactive
sudo without changing the remote host.

Before deploying remotely, verify the server's SSH host-key fingerprint through a trusted
source and add its verified key to the installer account's `~/.ssh/known_hosts`. An unknown
or changed host key stops the deployment. The **Ignore Host Keys** setting is intended only
for disposable lab installs; a deployment using it does not save a VOLTTRON public key.

On verified deployments, the installer prepares the VOLTTRON platform's ZeroMQ identity on
the target. After startup it checks the public key with `vctl auth servercred` and saves it
only if it matches. The private key stays on the platform. This does not enable federation.

Remote management actions such as agent install, library install, log tail, and delete run over SSH. Remote instance pages do not continuously poll SSH-heavy panels; use the refresh buttons for current log, agent, and library data.

### Manage driver devices

On an installer-managed platform with the web API enabled, install the Platform Driver
agent and any protocol libraries you need from **Installed Agents** and **Installed Libraries**.
Open **Manage Drivers** to add or edit a device under `devices/<campus>/<building>/<unit>`.
Reuse an existing CSV point registry or create one when saving the device. Removing a
device leaves its registry in the config store, since other devices may share it.

### Import a running platform

On **Instances**, select **Import Existing** to register a running modular ZeroMQ platform
without changing it. Provide its VOLTTRON_HOME and virtual environment; the config must
declare an `instance-name`. A remote import requires a verified SSH host key and key-based
access (there is no host-key bypass for imports). The installer saves the public key and
selected non-secret config settings, not the raw config. Use **Check for changes** to compare
the live values against the import. Imported records are read-only; **Forget import** removes
only the installer record.

## Testing

Install the development dependencies with `poetry install --with dev` and run
`poetry run pytest` from the repository root. This is the fast PR suite. It
uses NiceGUI's in-process user simulation; it needs no browser, VOLTTRON
platform, SSH server, or systemd target.

### Opt-in: native key provisioning

Use a Linux target Python environment with the compatible modular
`volttron-core`, `volttron-lib-auth`, `volttron-lib-zmq`, and PyZMQ dependencies installed. Pass its
interpreter explicitly; it does not have to be the installer test environment.
The test uses a temporary VOLTTRON home and does not start a service.

```bash
VOLTTRON_TEST_TARGET_PYTHON=/absolute/path/to/target-venv/bin/python \
    poetry run pytest integration_tests/test_native_identity.py
```

### Opt-in: local Ansible/systemd deployment

Run **inside a fresh disposable Ubuntu VM**, never on a production or developer
host. The VM needs systemd as PID 1, a non-root user with passwordless sudo,
Ansible (`ansible-playbook` and `ansible-galaxy`) on that user's PATH, `ss`
from `iproute2`, and network access for the pinned collection and target
packages. Install the installer development dependencies in the VM first.

```bash
VOLTTRON_TEST_DISPOSABLE_VM=1 \
    poetry run pytest integration_tests/test_systemd_deployment.py
```

The test deploys one standalone instance with web disabled, checks its systemd
service, public key and TCP listener state, and attempts to remove its unique
service even on failure. The deployment has a 30-minute deadline. Destroy the
VM after the run, including after timeout or cleanup failure: the installer can
change system packages and bootstrapped tools that the test does not undo.
This smoke test does not exercise deployment over SSH.

## Contributing to VOLTTRON

Please see the [contributing.md](CONTRIBUTING.md) document before contributing to this repository.

Please see [developing_on_modular.md](DEVELOPING_ON_MODULAR.md) document for developing your agents against volttron.

Full VOLTTRON documentation available at [VOLTTRON Readthedocs](https://volttron.readthedocs.io)

# Disclaimer Notice

This material was prepared as an account of work sponsored by an agency of the
United States Government.  Neither the United States Government nor the United
States Department of Energy, nor Battelle, nor any of their employees, nor any
jurisdiction or organization that has cooperated in the development of these
materials, makes any warranty, express or implied, or assumes any legal
liability or responsibility for the accuracy, completeness, or usefulness or any
information, apparatus, product, software, or process disclosed, or represents
that its use would not infringe privately owned rights.

Reference herein to any specific commercial product, process, or service by
trade name, trademark, manufacturer, or otherwise does not necessarily
constitute or imply its endorsement, recommendation, or favoring by the United
States Government or any agency thereof, or Battelle Memorial Institute. The
views and opinions of authors expressed herein do not necessarily state or
reflect those of the United States Government or any agency thereof.
