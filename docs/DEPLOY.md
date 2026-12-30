# Put a public demo online

This guide puts TaskFlow on a free Oracle Cloud server, where anyone can look around without a password and nobody can change anything. Allow an afternoon, most of it waiting.

**Never run a real application on this server.** Every visitor can read all jobs, with their payloads and results. Read [what a public demo opens](../SECURITY.md#a-public-demo) first.

- Replace `taskflow.example.com` with your own name everywhere.
- Blocks marked **PC** run on your computer. On Windows, use Git Bash. All others run on the server, from step 6 on in `~/TaskFlow`.
- Run one block at a time, and compare what you see before you go on.

## 1. Create the account

Sign up at [oracle.com/cloud/free](https://www.oracle.com/cloud/free/). **Choose the home region with care:** free servers exist only there, and you can't change it later. Pick one near your visitors.

Stay on the free account. It can't cost anything. Oracle asks for a card only to check who you are.

## 2. Create the server

If you have no SSH key yet, create one. Then print the public half:

```sh
# PC
ssh-keygen -t ed25519
cat ~/.ssh/id_ed25519.pub
```

In Oracle's console, open **Compute → Instances → Create instance**:

| Setting | Value |
|---|---|
| Image | Ubuntu 24.04, the normal one and not "Minimal" |
| Shape | Ampere, `VM.Standard.A1.Flex`, with 2 OCPUs and 12 GB. This is all that is free |
| Network | A new virtual cloud network with a public subnet, and a public IPv4 address. No IPv6 |
| SSH keys | Paste the public key |
| Boot volume | 100 GB. Up to 200 GB is free, over all servers together |

If Oracle says **"Out of host capacity"**, no free server is left at the moment. Try another availability domain, if your region has several, then try again some hours later. Upgrading to a paid account also helps, but then mistakes can cost money.

**Keep the address when the server is replaced.** The normal public address belongs to this server only. If you have to build a new one, change the name in step 4.

## 3. Open the network

Find the address you have now:

```sh
# PC
curl -4 https://checkip.amazonaws.com
```

In the console, open the instance's **subnet → Security → its security list → Ingress rules**. Leave exactly these TCP rules, and delete the one that opens port 22 to `0.0.0.0/0`:

| Source | Port | For |
|---|---|---|
| Your address, followed by `/32` | 22 | You, over SSH |
| `0.0.0.0/0` | 80 | Visitors. Only leads to HTTPS, and is needed for the certificate |
| `0.0.0.0/0` | 443 | Visitors |

The ICMP rules can stay. The server has a firewall of its own as well. Leave it alone: Docker opens 80 and 443 in it.

**If SSH stops working one day,** your own address has probably changed. Find it again and change the first rule. The console doesn't need SSH.

## 4. Point the name at the server

Create an `A` record for `taskflow.example.com` with the server's public address. Don't create an `AAAA` record, because the server answers only on IPv4.

- **On Cloudflare, set it to "DNS only"** (the grey cloud). With the orange cloud, all visitors would seem to come from Cloudflare and share one limit, so a few of them could lock out all others, and you.
- **Without a domain,** [duckdns.org](https://www.duckdns.org) gives you a free name such as `your-name.duckdns.org`.

Go on when this prints the server's address:

```sh
# PC
nslookup taskflow.example.com
```

## 5. Prepare the server

```sh
# PC
ssh ubuntu@taskflow.example.com
```

Install all updates:

```sh
sudo apt update && sudo apt full-upgrade --yes
```

Check that security updates install themselves. Both lines must end in `"1";`:

```sh
cat /etc/apt/apt.conf.d/20auto-upgrades
```

Install Docker from [its own repository](https://docs.docker.com/engine/install/ubuntu/):

```sh
sudo apt install --yes ca-certificates curl git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
```

```sh
sudo tee /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
```

```sh
sudo apt update
sudo apt install --yes docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker ubuntu
sudo reboot
```

Sign in again after a minute. This must print a table with no rows, and no error:

```sh
docker ps
```

Docker's own updates don't install themselves. Repeat the `full-upgrade` about once a month, and `sudo reboot` afterwards. TaskFlow comes back by itself.

## 6. Set up TaskFlow

```sh
git clone https://github.com/umarjaved204/TaskFlow.git ~/TaskFlow
cd ~/TaskFlow
```

Create `.env` with five random passwords:

```sh
(umask 077; while read -r line; do
  case $line in *_PASSWORD=) line=$line$(openssl rand -hex 16) ;; esac
  echo "$line"
done < .env.example > .env)
```

Add the settings of a public server. Change the name before you run this:

```sh
cat >> .env <<'END'

COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml
TASKFLOW_DOMAIN=taskflow.example.com
TASKFLOW_JOB_RETENTION_DAYS=7
END
```

Build the image. This takes some minutes:

```sh
docker compose build
```

Set the admin password. Anyone can reach the sign-in page, so **let a password manager make one with at least 20 characters**. Nothing appears while you type or paste it:

```sh
read -rsp 'Admin password: ' password; echo
hash=$(echo "$password" | docker compose run --rm --no-deps -T api python -m taskflow.admin hash-password) &&
  echo "TASKFLOW_ADMIN_PASSWORD_HASH=$hash" >> .env
unset password
```

Start everything:

```sh
docker compose up --detach --wait
```

Open `https://taskflow.example.com` and sign in. If the browser warns about the certificate, wait a minute. If it still does, `docker compose logs caddy` says why: usually the name doesn't point here yet, or port 80 is closed.

## 7. Turn on the demo

Create an application for the sample jobs, with a key, and turn on the demo:

```sh
docker compose exec api python -m taskflow.admin create-app demo
key=$(docker compose exec -T api python -m taskflow.admin create-key demo generator) &&
  printf 'TASKFLOW_DEMO=true\nCOMPOSE_PROFILES=demo\nTASKFLOW_DEMO_KEY=%s\n' "$key" >> .env
unset key
docker compose up --detach --wait
```

Open the address in a private window and click **View demo**. New jobs should appear about every 2 seconds.

## 8. Check it from outside

Blocked addresses. Every line must begin with `404`, except the last one with `200`:

```sh
# PC
for path in api/v1/jobs api%2Fv1/jobs docs docs.html openapi.json readyz ''; do
  curl -so /dev/null -w "%{http_code} /$path\n" "https://taskflow.example.com/$path"
done
```

Open ports. Only 22, 80 and 443 may be open, and 22 only because you are asking from your own address:

```sh
# PC
for port in 22 80 443 2019 5432 6379 8000; do
  timeout 3 bash -c "exec 3<>/dev/tcp/taskflow.example.com/$port" 2>/dev/null && echo "$port open" || echo "$port closed"
done
```

To see that 22 is closed to others, try it from another network, such as your phone's.

**Limits must count real visitors.** Sign in to the dashboard as the admin, then compare the address it logged with your own:

```sh
docker compose logs --no-log-prefix api | grep 'Admin signed in' | tail -n 1
```

```sh
# PC
curl -4 https://checkip.amazonaws.com
```

They must be the same. An address that begins with `172.` means that all visitors share one limit. Then check that the name isn't behind Cloudflare's orange cloud, and that `.env` has the `COMPOSE_FILE` line.

How many visitors it can take. This needs the repository and [uv](https://docs.astral.sh/uv/) on your computer, and lasts some seconds:

```sh
# PC, in backend/
uv run python load/visitors.py https://taskflow.example.com
```

It includes the way to the server, so somebody closer gets faster answers.

## 9. Back up

`deploy/backup.sh` copies the database to `~/backups` and keeps the newest seven. Try it. It prints the name of the new file:

```sh
sh deploy/backup.sh
```

Run it every night at 3:00, in the server's time, which is UTC:

```sh
(crontab -l 2>/dev/null; echo '0 3 * * * sh $HOME/TaskFlow/deploy/backup.sh >> $HOME/backups/log 2>&1') | crontab -
crontab -l
```

These copies are lost together with the server. Fetch the newest one now and then, together with `.env`, into a folder that you don't share. Both contain secrets:

```sh
# PC
scp ubuntu@taskflow.example.com:backups/latest.dump ubuntu@taskflow.example.com:TaskFlow/.env .
```

## 10. Try a restore

This restores a backup into a second, temporary Compose project next to the live one. The demo stands still for about a minute, so that both can be compared.

Save a query that counts the rows of every table:

```sh
cat > ~/count.sql <<'END'
SELECT format('SELECT %L, count(*) FROM %I', tablename, tablename)
FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename \gexec
END
```

Stop everything that writes, count, back up, and start again:

```sh
docker compose stop demo api scheduler worker
docker compose exec -T postgres psql -U taskflow -At < ~/count.sql > ~/live.txt
sh deploy/backup.sh
docker compose up --detach --wait
```

Restore into the temporary project. It uses only the normal Compose file, and starts nothing but Postgres:

```sh
trial() { docker compose --project-name taskflow-trial --file docker-compose.yml "$@"; }
trial run --rm roles
trial exec -T postgres pg_restore -U taskflow -d taskflow --exit-on-error < ~/backups/latest.dump
trial exec -T postgres psql -U taskflow -At < ~/count.sql > ~/trial.txt
```

Compare. This must print the counts and then `same`:

```sh
cat ~/trial.txt; diff ~/live.txt ~/trial.txt && echo same
```

Remove the temporary project. **Check the name twice: `--volumes` deletes the data of the project it names.**

```sh
docker compose --project-name taskflow-trial --file docker-compose.yml down --volumes
```

To restore for real, on this server or a new one, do steps 1 to 6 if needed, put back your `.env`, and follow [Restoring](OPERATIONS.md#restoring).

## 11. Install a new version

The demo is away for some seconds. No data is lost. Read the [notes on upgrading](OPERATIONS.md#upgrading) first.

```sh
git log -1 --format=%h
sh deploy/backup.sh
git pull
```

Write down the commit that the first line printed. Then:

```sh
docker compose pull postgres redis roles caddy
docker compose build --pull
docker compose up --detach --wait
docker compose restart caddy
```

Do the check for blocked addresses in [step 8](#8-check-it-from-outside) again. Old images fill the disk, so remove those that nothing uses:

```sh
docker image prune --force
```

**To go back,** use the commit you wrote down:

```sh
git checkout COMMIT
docker compose up --build --detach --wait
```

If the `migrate` service then fails with `Can't locate revision`, the new version had changed the database. [Restore](OPERATIONS.md#restoring) the backup you just made. Going back to before `0032` needs [more steps](OPERATIONS.md#going-back-to-before-0032). `git switch main` leads to the newest version again.

## 12. Turn it off

**Only the demo:** set `TASKFLOW_DEMO=false` in `.env`, then run `docker compose up --detach --wait`. This ends all visitors' sessions. The dashboard stays, for you alone.

The sample jobs carry on. To stop them too, delete the line `COMPOSE_PROFILES=demo` from `.env` and run:

```sh
docker compose --profile demo rm --stop --force demo
```

**Everything, with all data:**

```sh
docker compose --profile demo down --volumes
```

Then terminate the instance in Oracle's console, with its boot volume, and delete the DNS record.

## What to expect

- **Oracle may take the server back.** It calls a free server idle if its CPU, network and memory all stay under 20% for 7 days, which is likely here. Build a new one with this guide, and change the address in step 4.
- **Nobody watches it.** Look now and then, and check the disk with `df -h /`.
- **It is one machine.** While it restarts, the demo is away.
