/* Adds a "NAS Media" icon to the PS5 home screen that opens the media server.
 *
 * The install steps follow ps5-payload-websrv, Copyright (C) 2024 John Törnblom.
 * This file is free software under the GNU GPL, version 3 or later:
 * <http://www.gnu.org/licenses/>. */

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

#include <ps5/kernel.h>

#define TITLE_ID "NASM00001"
#define APP_DIR "/user/app/" TITLE_ID

__asm__(".section .rodata\n"
        ".global icon0\n.global icon0_end\n"
        "icon0:\n.incbin \"icon0.png\"\nicon0_end:\n"
        ".previous\n");
extern const uint8_t icon0[], icon0_end[];

/* server.py replaces this placeholder with the address of the NAS. */
static volatile const char server_url[256] = "@@NAS_MEDIA_URL@@";

typedef struct {
  char unused[45];
  char message[3075];
} notify_request_t;

int sceKernelSendNotificationRequest(int, notify_request_t *, size_t, int);
int sceAppInstUtilInitialize(void);
int sceAppInstUtilAppInstallAll(void *);

static void notify(const char *message) {
  notify_request_t request;
  memset(&request, 0, sizeof request);
  snprintf(request.message, sizeof request.message, "%s", message);
  sceKernelSendNotificationRequest(0, &request, sizeof request, 0);
}

static int fail(const char *step, int code) {
  char message[128];
  snprintf(message, sizeof message, "NAS-MEDIA: ERROR %s (0x%x)", step, (unsigned)code);
  puts(message);
  fflush(stdout);
  notify(message);
  return 1;
}

static int make_dir(const char *path) {
  return mkdir(path, 0755) && errno != EEXIST ? -1 : 0;
}

static int write_file(const char *path, const void *data, size_t size) {
  FILE *file = fopen(path, "wb");
  if (!file) return -1;
  int bad = fwrite(data, 1, size, file) != size;
  return fclose(file) || bad ? -1 : 0;
}

static int install(void) {
  int (*install_title)(const char *, const char *, void *) = 0;
  uint32_t handle;
  /* sceAppInstUtilAppInstallTitleDir is missing on some firmware versions. */
  if (!kernel_dynlib_handle(-1, "libSceAppInstUtil.sprx", &handle))
    install_title = (void *)kernel_dynlib_resolve(-1, handle, "Wudg3Xe3heE");
  if (install_title) return install_title(TITLE_ID, "/user/app/", 0);
  return sceAppInstUtilAppInstallAll(0);
}

int main(void) {
  char url[sizeof server_url], param[1024];
  int error;

  for (size_t i = 0; i < sizeof url; i++) url[i] = server_url[i];
  url[sizeof url - 1] = 0;
  if (strncmp(url, "http://", 7)) return fail("no server address", 0);

  int length = snprintf(param, sizeof param,
                        "{\n"
                        "  \"titleId\": \"" TITLE_ID "\",\n"
                        "  \"deeplinkUri\": \"%s\",\n"
                        "  \"localizedParameters\": {\n"
                        "    \"defaultLanguage\": \"en-US\",\n"
                        "    \"en-US\": { \"titleName\": \"NAS Media\" }\n"
                        "  }\n"
                        "}\n", url);

  kernel_set_ucred_authid(-1, 0x4801000000000013L);
  if ((error = sceAppInstUtilInitialize())) return fail("init", error);
  if (make_dir(APP_DIR) || make_dir(APP_DIR "/sce_sys")) return fail("mkdir", errno);
  if (write_file(APP_DIR "/sce_sys/param.json", param, length) ||
      write_file(APP_DIR "/sce_sys/icon0.png", icon0, icon0_end - icon0))
    return fail("write", errno);
  if ((error = install())) return fail("install", error);

  puts("NAS-MEDIA: OK");
  fflush(stdout);
  notify("NAS Media finns nu på hemskärmen");
  return 0;
}
