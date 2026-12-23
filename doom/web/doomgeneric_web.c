#include "doomgeneric.h"
#include "doomtype.h"
#include "doomkeys.h"
#include "i_video.h"

#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define FB_W DOOMGENERIC_RESX
#define FB_H DOOMGENERIC_RESY
#define FB_PIXELS (FB_W * FB_H)
#define FB_PAL 768
#define FB_TOTAL (FB_PIXELS + FB_PAL)
#define KQ_SIZE 128

static unsigned char *s_map = NULL;
static int s_keyfd = -1;
static unsigned short s_keyq[KQ_SIZE];
static unsigned int s_head = 0, s_tail = 0;

static void queue_key(int pressed, unsigned char key)
{
    unsigned int next = (s_head + 1) % KQ_SIZE;
    if (next != s_tail) {
        s_keyq[s_head] = (unsigned short)(((pressed ? 1 : 0) << 8) | key);
        s_head = next;
    }
}

void DG_Init()
{
    int fd = open("/tmp/doom_fb", O_RDWR | O_CREAT, 0666);
    if (fd >= 0) {
        if (ftruncate(fd, FB_TOTAL) == 0) {
            s_map = mmap(NULL, FB_TOTAL, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
            if (s_map == MAP_FAILED)
                s_map = NULL;
        }
        close(fd);
    }
    if (s_map)
        memset(s_map, 0, FB_TOTAL);

    if (mkfifo("/tmp/doom_in", 0666) != 0 && errno != EEXIST) {
        /* ignore */
    }
    s_keyfd = open("/tmp/doom_in", O_RDONLY | O_NONBLOCK);
}

void DG_DrawFrame()
{
    if (s_map) {
        memcpy(s_map, DG_ScreenBuffer, FB_PIXELS);
        unsigned char *p = s_map + FB_PIXELS;
        for (int i = 0; i < 256; i++) {
            p[i * 3 + 0] = (unsigned char)colors[i].r;
            p[i * 3 + 1] = (unsigned char)colors[i].g;
            p[i * 3 + 2] = (unsigned char)colors[i].b;
        }
    }
    if (s_keyfd >= 0) {
        unsigned char buf[128];
        ssize_t n;
        while ((n = read(s_keyfd, buf, sizeof(buf))) > 0) {
            for (ssize_t i = 0; i + 1 < n; i += 2)
                queue_key(buf[i], buf[i + 1]);
        }
    }
}

void DG_SleepMs(uint32_t ms)
{
    usleep(ms * 1000);
}

uint32_t DG_GetTicksMs()
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000 + ts.tv_nsec / 1000000);
}

int DG_GetKey(int *pressed, unsigned char *doomKey)
{
    if (s_head == s_tail)
        return 0;
    unsigned short kd = s_keyq[s_tail];
    s_tail = (s_tail + 1) % KQ_SIZE;
    *pressed = (kd >> 8) & 1;
    *doomKey = (unsigned char)(kd & 0xff);
    return 1;
}

void DG_SetWindowTitle(const char *title)
{
    (void)title;
}

int main(int argc, char **argv)
{
    doomgeneric_Create(argc, argv);
    while (1) {
        doomgeneric_Tick();
    }
    return 0;
}
