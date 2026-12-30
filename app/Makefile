# Needs https://github.com/ps5-payload-dev/sdk, clang and lld. Run: make PS5_PAYLOAD_SDK=/opt/ps5-payload-sdk
ifndef PS5_PAYLOAD_SDK
    $(error PS5_PAYLOAD_SDK is undefined)
endif
include $(PS5_PAYLOAD_SDK)/toolchain/prospero.mk

VIREE_Apps.elf: main.c page.html icon0.png
	$(CC) -Os -Wall -Wextra -Werror -o $@ main.c -lSceUserService -lSceSystemService -lSceAppInstUtil
	$(STRIP) --strip-unneeded $@
