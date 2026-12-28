FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ARG ENGRAM_VERSION=3.8.0
ARG TARGETARCH=amd64
RUN python -c "import urllib.request as u, hashlib, tarfile; \
v='${ENGRAM_VERSION}'; f=f'engram_{v}_linux_${TARGETARCH}.tar.gz'; \
base=f'https://github.com/Gentleman-Programming/engram/releases/download/v{v}/'; \
u.urlretrieve(base+f, f); \
sums=u.urlopen(base+'checksums.txt').read().decode(); \
want=next(l.split()[0] for l in sums.splitlines() if l.endswith(f)); \
assert hashlib.sha256(open(f,'rb').read()).hexdigest()==want, 'checksum incorrecto'; \
tarfile.open(f).extract('engram', '/usr/local/bin')" \
 && rm engram_*.tar.gz \
 && useradd --uid 1000 app && mkdir /data && chown app /data

WORKDIR /app
COPY server.py bridge.py limits.py engram.py keys.py backup.py sensitive.py audit.py acl.py tools.py web.py dashboard.html cli-auth.html test.py testkit.py ./
USER app
ENTRYPOINT ["python", "server.py"]
