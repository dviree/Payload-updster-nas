/* VIREE Apps: a background ELF for the PS5 with one page and an update button.
 * Starting the ELF opens the page (http://127.0.0.1:4207/); it is also a tile in the Media tab. Downloads, checksums and storage
 * are left to Payload Manager (port 8084, PAYLOAD_API.md in itsPLK/ps5-payload-manager). */
#include <arpa/inet.h>
#include <errno.h>
#include <ifaddrs.h>
#include <netinet/in.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>
#ifndef HOST_TEST
#include <ps5/kernel.h>
#include <ps5/klog.h>
#include <sys/syscall.h>
#endif

#ifndef WEB_PORT
#define WEB_PORT 4207
#endif
#ifndef PM_PORT
#define PM_PORT 8084
#endif
#define TILE_ID "VRAP00002"
#define OLD_TILE_ID "VRAP00001" /* the first version's, never shown */
#define DATA_DIR "/data/viree_apps"

#define INCBIN(name, file) \
    __asm__(".section .rodata\n.global " #name "\n.global " #name "_end\n" #name ":\n.incbin \"" file "\"\n" \
            #name "_end:\n.byte 0\n.previous\n"); \
    extern const char name[], name##_end[]
INCBIN(page_html, "page.html");
INCBIN(icon_png, "icon0.png");

struct app {
    const char *id, *name, *source;
    char have[48], latest[48], slot[160], say[160];
    int update; /* Payload Manager has a newer one */
};
static struct app apps[] = {
    { .id = "viree-vi", .name = "VIREE VI", .source = "https://raw.githubusercontent.com/dviree/VIREE-VI/main/repo.json" },
    { .id = "fruitbasket-port", .name = "FruitBasket Port", .source = "https://raw.githubusercontent.com/dviree/FruitBasket-port/main/repo.json" },
};
#define APPS (sizeof(apps) / sizeof(apps[0]))

static pthread_mutex_t mx = PTHREAD_MUTEX_INITIALIZER; /* apps' texts and busy */
static int busy;
static char summary[200] = "";
static char tile[120] = "";       /* what became of the tile */

/* --- PS5 --- */

static void notify(const char *fmt, ...) {
    struct { char unused[45]; char message[3075]; } r;
    va_list ap;
    memset(&r, 0, sizeof(r));
    va_start(ap, fmt);
    vsnprintf(r.message, sizeof(r.message), fmt, ap);
    va_end(ap);
#ifndef HOST_TEST
    int sceKernelSendNotificationRequest(int, void *, size_t, int);
    sceKernelSendNotificationRequest(0, &r, sizeof(r), 0);
#else
    fprintf(stderr, "notify: %s\n", r.message);
#endif
}

#ifndef HOST_TEST
int sceAppInstUtilInitialize(void);
int sceAppInstUtilAppInstallAll(void *);
int sceAppInstUtilAppUnInstall(const char *);
int sceAppInstUtilTerminate(void);
int sceUserServiceInitialize(const int *);
int sceSystemServiceLaunchWebBrowser(const char *, void *);

static int file_is(const char *path, const char *data, size_t size) {
    FILE *f = fopen(path, "rb");
    size_t at = 0;
    int c;
    if (!f) return 0;
    while ((c = fgetc(f)) != EOF && at < size && (char)c == data[at]) at++;
    fclose(f);
    return c == EOF && at == size;
}

static int file_put(const char *path, const char *data, size_t size) {
    FILE *f = fopen(path, "wb");
    if (!f) return -1;
    size_t n = fwrite(data, 1, size, f);
    return fclose(f) || n != size ? -1 : 0;
}

/* The tile in the Media tab, put in the same way as Payload Manager's (src/app_installer.c there).
 * It needs sceUserServiceInitialize first. again = also when it is in already. Returns 0 or the error; step says where. */
static int tile_setup(int again, const char **step) {
    static const char param[] =
        "{\n    \"titleId\": \"" TILE_ID "\",\n    \"applicationCategoryType\": 65536,\n"
        "    \"deeplinkUri\": \"http://127.0.0.1:4207/\",\n    \"localizedParameters\": {\n"
        "        \"defaultLanguage\": \"en-US\",\n        \"en-US\": {\n            \"titleName\": \"VIREE Apps\"\n        }\n    }\n}\n";
    const char *pp = "/user/app/" TILE_ID "/sce_sys/param.json", *ip = "/user/app/" TILE_ID "/sce_sys/icon0.png";
    const char *done = DATA_DIR "/tile_installed.txt"; /* written only when the PS5 took the tile */
    size_t icon_size = (size_t)(icon_png_end - icon_png);
    int (*install)(const char *, const char *, void *) = NULL;
    struct stat st;
    uint32_t handle = 0;
    int rc;

    *step = "redan på plats";
    if (!again && file_is(done, TILE_ID, strlen(TILE_ID)) && file_is(pp, param, sizeof(param) - 1) && file_is(ip, icon_png, icon_size)) return 0;
    remove(done);
    *step = "start";
    if ((rc = sceAppInstUtilInitialize())) return rc;
    *step = "filer";
    mkdir("/user/app", 0755);
    mkdir("/user/app/" TILE_ID, 0755);
    mkdir("/user/app/" TILE_ID "/sce_sys", 0755);
    if (file_put(pp, param, sizeof(param) - 1) || file_put(ip, icon_png, icon_size)) {
        rc = errno ? errno : -1;
        sceAppInstUtilTerminate();
        return rc;
    }
    if (!kernel_dynlib_handle(-1, "libSceAppInstUtil.sprx", &handle))
        install = (int (*)(const char *, const char *, void *))kernel_dynlib_resolve(-1, handle, "Wudg3Xe3heE"); /* sceAppInstUtilAppInstallTitleDir */
    *step = install ? "installation" : "installation av alla";
    rc = install ? install(TILE_ID, "/user/app/", NULL) : sceAppInstUtilAppInstallAll(NULL);
    if (!rc) {
        file_put(done, TILE_ID, strlen(TILE_ID));
        if (!stat("/user/app/" OLD_TILE_ID, &st)) sceAppInstUtilAppUnInstall(OLD_TILE_ID);
    }
    sceAppInstUtilTerminate();
    return rc;
}
#endif

/* Returns 0 when the PS5 took the tile. */
static int tile_put(int again) {
    const char *step = "test";
    int rc = 0;
#ifndef HOST_TEST
    rc = tile_setup(again, &step);
#else
    (void)again;
#endif
    pthread_mutex_lock(&mx);
    if (rc) snprintf(tile, sizeof(tile), "Rutan under Media: fel 0x%08x (%s)", (unsigned)rc, step);
    else snprintf(tile, sizeof(tile), "Rutan under Media: PS5 tog emot den (%s)", step);
    pthread_mutex_unlock(&mx);
    return rc;
}

static void own_address(char *out, size_t size) {
    struct ifaddrs *all, *i;
    snprintf(out, size, "PS5-IP");
    if (getifaddrs(&all)) return;
    for (i = all; i; i = i->ifa_next) {
        if (!i->ifa_addr || i->ifa_addr->sa_family != AF_INET) continue;
        uint32_t ip = ntohl(((struct sockaddr_in *)(void *)i->ifa_addr)->sin_addr.s_addr);
        if (ip >> 24 == 0 || ip >> 24 == 127) continue;
        snprintf(out, size, "%u.%u.%u.%u", ip >> 24, ip >> 16 & 255, ip >> 8 & 255, ip & 255);
        break;
    }
    freeifaddrs(all);
}

/* After the port is open: say where the page is, open it, put the tile in. */
static void *setup_thread(void *arg) {
    char ip[32];
    (void)arg;
    own_address(ip, sizeof(ip));
    notify("VIREE Apps | klar: http://%s:%d", ip, WEB_PORT);
#ifndef HOST_TEST
    int user = 256, rc;
    if ((rc = sceUserServiceInitialize(&user))) klog_printf("VIREE Apps: sceUserServiceInitialize 0x%08x\n", (unsigned)rc);
    if ((rc = sceSystemServiceLaunchWebBrowser("http://127.0.0.1:4207/", NULL)))
        notify("VIREE Apps | webbläsaren öppnades inte (0x%08x). Öppna http://%s:%d på mobilen.", (unsigned)rc, ip, WEB_PORT);
#endif
    if (tile_put(0)) notify("VIREE Apps | %s", tile);
    return NULL;
}

/* --- Payload Manager --- */

static int connect_local(int port, int timeout_s) {
    struct sockaddr_in a;
    struct timeval tv = { timeout_s, 0 };
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    memset(&a, 0, sizeof(a));
    a.sin_family = AF_INET;
    a.sin_port = htons((uint16_t)port);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, (struct sockaddr *)&a, sizeof(a))) { close(fd); return -1; }
    return fd;
}

static int write_all(int fd, const char *p, size_t n) {
    while (n) {
        ssize_t k = write(fd, p, n);
        if (k <= 0) return -1;
        p += k;
        n -= (size_t)k;
    }
    return 0;
}

/* The JSON body of the answer in buf, or NULL when nothing answered. */
static const char *pm(const char *method, const char *path, int timeout_s, char *buf, size_t size) {
    char req[600];
    size_t total = 0;
    ssize_t r;
    int fd = connect_local(PM_PORT, timeout_s);
    if (fd < 0) return NULL;
    int n = snprintf(req, sizeof(req), "%s %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-PLDMGR-Request: 1\r\n"
                     "Content-Length: 0\r\nConnection: close\r\n\r\n", method, path, PM_PORT);
    if (n <= 0 || (size_t)n >= sizeof(req) || write_all(fd, req, (size_t)n)) { close(fd); return NULL; }
    while (total + 1 < size && (r = read(fd, buf + total, size - 1 - total)) > 0) total += (size_t)r;
    buf[total] = 0;
    close(fd);
    char *body = strstr(buf, "\r\n\r\n");
    return body ? body + 4 : NULL;
}

/* Start of the value of key before end, or NULL. */
static const char *js_val(const char *js, const char *end, const char *key) {
    char k[64];
    int n = snprintf(k, sizeof(k), "\"%s\"", key);
    for (const char *p = js; (p = strstr(p, k)) && p < end; p += n) {
        const char *v = p + n;
        while (*v == ' ' || *v == '\n' || *v == '\r' || *v == '\t') v++;
        if (*v++ != ':') continue;
        while (*v == ' ' || *v == '\n' || *v == '\r' || *v == '\t') v++;
        return v;
    }
    return NULL;
}
static int js_true(const char *js, const char *end, const char *key) {
    const char *v = js_val(js, end, key);
    return v && !strncmp(v, "true", 4);
}
/* Copies a string value. Quotes, backslashes and control characters are left out, so it can go into our own JSON. */
static void js_str(const char *js, const char *end, const char *key, char *out, size_t size) {
    const char *v = js_val(js, end, key);
    size_t n = 0;
    out[0] = 0;
    if (!v || *v != '"') return;
    for (v++; *v && *v != '"'; v++) {
        if (*v == '\\' && v[1]) { v++; continue; }
        if ((unsigned char)*v >= 32 && n + 1 < size) out[n++] = *v;
    }
    out[n] = 0;
}

static void url_encode(const char *in, char *out, size_t size) {
    size_t n = 0;
    for (; *in && n + 4 < size; in++) {
        unsigned char c = (unsigned char)*in;
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || strchr("-_.~", c)) out[n++] = (char)c;
        else n += (size_t)snprintf(out + n, size - n, "%%%02X", c);
    }
    out[n] = 0;
}

static void say(struct app *a, const char *fmt, ...) {
    va_list ap;
    pthread_mutex_lock(&mx);
    va_start(ap, fmt);
    vsnprintf(a->say, sizeof(a->say), fmt, ap);
    va_end(ap);
    pthread_mutex_unlock(&mx);
}

/* What went wrong, in words. body may be NULL. */
static void say_error(struct app *a, const char *body) {
    char code[64] = "", text[96] = "";
    if (!body) { say(a, "Payload Manager svarar inte. Starta den och försök igen."); return; }
    js_str(body, body + strlen(body), "error", code, sizeof(code));
    js_str(body, body + strlen(body), "message", text, sizeof(text));
    if (!strcmp(code, "api_disabled")) say(a, "Slå på Payload API i Payload Managers inställningar.");
    else if (!strcmp(code, "not_found")) say(a, "Payload Manager 0.6.5 eller nyare krävs.");
    else if (!strcmp(code, "busy")) say(a, "Payload Manager är upptagen. Försök igen strax.");
    else if (!strcmp(code, "download_failed")) say(a, "Nedladdningen misslyckades. Inget ändrades.");
    else if (!strcmp(code, "launch_failed")) say(a, "Kunde inte starta.");
    else say(a, "Fel: %s", text[0] ? text : code[0] ? code : "okänt svar från Payload Manager");
}

/* Reads what is installed and what GitHub has. Only the copy from our own source counts. -1 = error (said). */
static int app_check(struct app *a, int refresh) {
    static char buf[32768]; /* one worker */
    char path[256], src[256], slot[160] = "", have[48] = "", latest[48] = "";
    int update = 0, stale = 0;
    snprintf(path, sizeof(path), "/api/v1/status?id=%s%s", a->id, refresh ? "&refresh=1" : "");
    const char *b = pm("GET", path, 90, buf, sizeof(buf));
    if (!b || !js_true(b, b + strlen(b), "ok")) { say_error(a, b); return -1; }
    const char *user = strstr(a->source, "/dviree/");
    size_t user_n = (size_t)(strstr(user + 8, "/") - user) + 1; /* "/dviree/<repo>/" */
    char want[80];
    snprintf(want, sizeof(want), "%.*s", (int)user_n, user);
    for (const char *s = strstr(b, "\"slot\""); s;) {
        const char *next = strstr(s + 6, "\"slot\""), *end = next ? next : b + strlen(b);
        js_str(s, end, "source_url", src, sizeof(src));
        if (strstr(src, want)) {
            js_str(s, end, "slot", slot, sizeof(slot));
            js_str(s, end, "installed_version", have, sizeof(have));
            js_str(s, end, "latest_version", latest, sizeof(latest));
            update = js_true(s, end, "update_available");
            stale = js_true(s, end, "stale");
            break;
        }
        s = next;
    }
    pthread_mutex_lock(&mx);
    snprintf(a->slot, sizeof(a->slot), "%s", slot);
    snprintf(a->have, sizeof(a->have), "%s", have);
    snprintf(a->latest, sizeof(a->latest), "%s", latest);
    a->update = update;
    pthread_mutex_unlock(&mx);
    if (stale) { say(a, "Kunde inte nå GitHub."); return -1; }
    say(a, !slot[0] ? "Inte installerad" : update ? "Ny version finns" : "Senaste versionen");
    return 0;
}

/* 1 = a new version was put in, 0 = nothing new, -1 = error (said). */
static int app_update(struct app *a) {
    static char buf[16384];
    char path[560], enc[400], was[48];
    const char *b;
    say(a, "Söker på GitHub …");
    if (app_check(a, 1)) return -1;
    if (a->slot[0] && !a->update) return 0;
    snprintf(was, sizeof(was), "%s", a->have);
    say(a, a->latest[0] ? "Hämtar %s …" : "Hämtar från GitHub …", a->latest);
    if (a->slot[0]) {
        url_encode(a->slot, enc, sizeof(enc));
        snprintf(path, sizeof(path), "/api/v1/update?slot=%s", enc);
        b = pm("POST", path, 180, buf, sizeof(buf));
    } else {
        /* The API only updates. A first install takes the calls behind Payload Manager's own buttons;
         * adding a source that is already there fails, which is fine. */
        url_encode(a->source, enc, sizeof(enc));
        snprintf(path, sizeof(path), "/sources_add?url=%s", enc);
        pm("POST", path, 60, buf, sizeof(buf));
        snprintf(path, sizeof(path), "/repository_install?id=%s&source_url=%s&mode=keep_both", a->id, enc);
        b = pm("POST", path, 180, buf, sizeof(buf));
    }
    if (!b || !js_true(b, b + strlen(b), "ok")) { say_error(a, b); return -1; }
    if (app_check(a, 0)) return -1;
    if (!a->slot[0] || a->update) { say(a, "Installationen kunde inte bekräftas."); return -1; }
    if (was[0]) say(a, "Uppdaterad från %s. Tryck Starta för att köra den.", was);
    else say(a, "Installerad. Tryck Starta för att köra den.");
    return 1;
}

/* --- Jobs: one at a time, in a thread of its own --- */

struct job { char kind; struct app *a; };

static void *job_thread(void *arg) {
    struct job j = *(struct job *)arg;
    char text[200] = "";
    free(arg);
    if (j.kind == 't') {
        snprintf(text, sizeof(text), "%s", tile_put(1) ? "Rutan kunde inte läggas in" : "Klart. Titta under Media på hemskärmen.");
    } else if (j.kind == 'l') {
        static char buf[8192];
        char path[560], enc[400];
        say(j.a, "Startar …");
        url_encode(j.a->slot, enc, sizeof(enc));
        snprintf(path, sizeof(path), "/api/v1/launch?slot=%s", enc);
        const char *b = pm("POST", path, 30, buf, sizeof(buf));
        if (!b || !js_true(b, b + strlen(b), "ok")) say_error(j.a, b);
        else say(j.a, "Startad");
    } else {
        int done = 0, bad = 0;
        for (size_t i = 0; i < APPS; i++) {
            int r = j.kind == 'u' ? app_update(&apps[i]) : app_check(&apps[i], 0);
            done += r > 0;
            bad += r < 0;
        }
        if (j.kind == 'u') {
            if (bad) snprintf(text, sizeof(text), "%d hämtade, %d misslyckades", done, bad);
            else if (done) snprintf(text, sizeof(text), "Klart: %d hämtade", done);
            else snprintf(text, sizeof(text), "Allt är redan uppdaterat");
            notify("VIREE Apps | %s", text);
        }
    }
    pthread_mutex_lock(&mx);
    snprintf(summary, sizeof(summary), "%s", text);
    busy = 0;
    pthread_mutex_unlock(&mx);
    return NULL;
}

/* 0 = started, -1 = another job runs. */
static int job_start(char kind, struct app *a) {
    pthread_t th;
    struct job *j;
    pthread_mutex_lock(&mx);
    int was = busy;
    busy = 1;
    if (!was) summary[0] = 0;
    pthread_mutex_unlock(&mx);
    if (was) return -1;
    if ((j = malloc(sizeof(*j)))) {
        j->kind = kind;
        j->a = a;
        if (!pthread_create(&th, NULL, job_thread, j)) { pthread_detach(th); return 0; }
        free(j);
    }
    pthread_mutex_lock(&mx);
    busy = 0;
    pthread_mutex_unlock(&mx);
    return -1;
}

/* --- Web --- */

static void reply(int fd, const char *status, const char *type, const char *body, size_t n) {
    char h[256];
    int k = snprintf(h, sizeof(h), "HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %zu\r\n"
                     "Cache-Control: no-store\r\nConnection: close\r\n\r\n", status, type, n);
    if (!write_all(fd, h, (size_t)k)) write_all(fd, body, n);
}

static void reply_state(int fd) {
    char out[4096];
    size_t n;
    pthread_mutex_lock(&mx);
    n = (size_t)snprintf(out, sizeof(out), "{\"busy\":%s,\"summary\":\"%s\",\"tile\":\"%s\",\"apps\":[", busy ? "true" : "false", summary, tile);
    for (size_t i = 0; i < APPS; i++)
        n += (size_t)snprintf(out + n, sizeof(out) - n, "%s{\"id\":\"%s\",\"name\":\"%s\",\"have\":\"%s\",\"latest\":\"%s\",\"update\":%s,\"say\":\"%s\"}",
                              i ? "," : "", apps[i].id, apps[i].name, apps[i].have, apps[i].latest, apps[i].update ? "true" : "false", apps[i].say);
    pthread_mutex_unlock(&mx);
    n += (size_t)snprintf(out + n, sizeof(out) - n, "]}");
    reply(fd, "200 OK", "application/json; charset=utf-8", out, n);
}

/* 1 = a newer copy of this ELF asked this one to end. */
static int handle(int fd, const struct sockaddr_in *peer) {
    char req[8192];
    size_t n = 0;
    ssize_t r;
    struct timeval tv = { 5, 0 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    req[0] = 0;
    while (n + 1 < sizeof(req) && !strstr(req, "\r\n\r\n") && (r = read(fd, req + n, sizeof(req) - 1 - n)) > 0) { n += (size_t)r; req[n] = 0; }
    if (!strstr(req, "\r\n\r\n")) return 0;
    if (!strncmp(req, "GET / ", 6)) reply(fd, "200 OK", "text/html; charset=utf-8", page_html, (size_t)(page_html_end - page_html));
    else if (!strncmp(req, "GET /icon.png ", 14)) reply(fd, "200 OK", "image/png", icon_png, (size_t)(icon_png_end - icon_png));
    else if (!strncmp(req, "GET /api/state ", 15)) reply_state(fd);
    else if (!strncmp(req, "POST /", 6)) {
        /* Browsers do not let other sites send this header. */
        if (!strcasestr(req, "\r\nX-VIREE-Apps: 1\r\n")) { reply(fd, "403 Forbidden", "text/plain", "forbidden", 9); return 0; }
        if (!strncmp(req, "POST /api/quit ", 15) && peer->sin_addr.s_addr == htonl(INADDR_LOOPBACK)) {
            reply(fd, "200 OK", "text/plain", "ok", 2);
            return 1;
        }
        int rc = -2;
        if (!strncmp(req, "POST /api/update ", 17)) rc = job_start('u', NULL);
        else if (!strncmp(req, "POST /api/check ", 16)) rc = job_start('c', NULL);
        else if (!strncmp(req, "POST /api/tile ", 15)) rc = job_start('t', NULL);
        else for (size_t i = 0; i < APPS; i++) {
            char line[96];
            int k = snprintf(line, sizeof(line), "POST /api/launch/%s ", apps[i].id);
            if (!strncmp(req, line, (size_t)k) && apps[i].slot[0]) rc = job_start('l', &apps[i]);
        }
        if (rc == -2) reply(fd, "404 Not Found", "text/plain", "not found", 9);
        else reply(fd, rc ? "409 Conflict" : "202 Accepted", "application/json", "{}", 2);
    } else reply(fd, "404 Not Found", "text/plain", "not found", 9);
    return 0;
}

/* Asks an older running copy to end, then takes the port. */
static int listen_web(void) {
    static const char quit[] = "POST /api/quit HTTP/1.1\r\nHost: 127.0.0.1\r\nX-VIREE-Apps: 1\r\n\r\n";
    struct sockaddr_in a;
    char answer[256];
    int one = 1, fd = connect_local(WEB_PORT, 3);
    if (fd >= 0) {
        if (!write_all(fd, quit, sizeof(quit) - 1)) while (read(fd, answer, sizeof(answer)) > 0) {}
        close(fd);
    }
    if ((fd = socket(AF_INET, SOCK_STREAM, 0)) < 0) return -1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    memset(&a, 0, sizeof(a));
    a.sin_family = AF_INET;
    a.sin_port = htons(WEB_PORT);
    a.sin_addr.s_addr = htonl(INADDR_ANY);
    for (int i = 0; i < 20; i++) {
        if (!bind(fd, (struct sockaddr *)&a, sizeof(a)) && !listen(fd, 8)) return fd;
        usleep(500000);
    }
    close(fd);
    return -1;
}

int main(void) {
    signal(SIGPIPE, SIG_IGN);
#ifndef HOST_TEST
    syscall(SYS_thr_set_name, -1, "VIREE_Apps");
    mkdir(DATA_DIR, 0777);
#endif
    int ls = listen_web();
    if (ls < 0) { notify("VIREE Apps | port %d är upptagen", WEB_PORT); return 1; }
    pthread_t th;
    if (!pthread_create(&th, NULL, setup_thread, NULL)) pthread_detach(th);
    for (;;) {
        struct sockaddr_in peer;
        socklen_t len = sizeof(peer);
        int fd = accept(ls, (struct sockaddr *)&peer, &len);
        if (fd < 0) { usleep(100000); continue; }
        int stop = handle(fd, &peer);
        close(fd);
        if (stop) break;
    }
    close(ls);
    return 0;
}
