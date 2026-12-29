# Needs https://github.com/ps5-payload-dev/sdk, clang and lld. Run: make PS5_PAYLOAD_SDK=/opt/ps5-payload-sdk
ifndef PS5_PAYLOAD_SDK
    $(error PS5_PAYLOAD_SDK is undefined)
endif
include $(PS5_PAYLOAD_SDK)/toolchain/prospero.mk

nas-media.elf: main.c icon0.png
	$(CC) -O1 -Wall -Werror -o $@ main.c -lkernel_sys -lSceAppInstUtil

clean:
	rm -f nas-media.elf
