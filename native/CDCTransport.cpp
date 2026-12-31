#include "CDCTransport.h"
#include <chrono>
#include <cstdio>
#include <cstring>
#include <cerrno>
#include <fcntl.h>
#include <sys/select.h>
#include <cstdlib>
#include <sys/ioctl.h>
#include <termios.h>
#include <unistd.h>
#ifdef __APPLE__
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/serial/IOSerialKeys.h>
#endif

using namespace Heimdall;

#if defined(__APPLE__) && !defined(ODIN_CDC_PTY_TEST)
static int number(io_registry_entry_t obj, CFStringRef key) {
    CFTypeRef value = IORegistryEntryCreateCFProperty(obj, key, kCFAllocatorDefault, 0);
    int n = -1;
    if (value && CFGetTypeID(value) == CFNumberGetTypeID())
        CFNumberGetValue((CFNumberRef)value, kCFNumberIntType, &n);
    if (value) CFRelease(value);
    return n;
}

static bool samsung(io_registry_entry_t node) {
    io_registry_entry_t parent;
    IOObjectRetain(node);
    while (IORegistryEntryGetParentEntry(node, kIOServicePlane, &parent) == KERN_SUCCESS) {
        IOObjectRelease(node);
        node = parent;
        if (IOObjectConformsTo(node, "IOUSBHostDevice") || IOObjectConformsTo(node, "IOUSBDevice")) {
            bool match = number(node, CFSTR("idVendor")) == 0x04e8 &&
                         number(node, CFSTR("idProduct")) == 0x685d;
            IOObjectRelease(node);
            return match;
        }
    }
    IOObjectRelease(node);
    return false;
}
#endif

std::vector<std::string> CDCTransport::discover() {
    std::vector<std::string> paths;
#ifdef ODIN_CDC_PTY_TEST
    // Only the isolated integration-test executable includes this branch.
    const char *test = getenv("ODIN_TEST_PTY");
    if (test && (!strncmp(test,"/dev/pts/",9) || !strncmp(test,"/dev/ttys",9)))
        paths.push_back(test);
#elif defined(__APPLE__)
    io_iterator_t it;
    if (IOServiceGetMatchingServices(kIOMainPortDefault,
            IOServiceMatching(kIOSerialBSDServiceValue), &it) != KERN_SUCCESS) return paths;
    while (io_object_t obj = IOIteratorNext(it)) {
        CFTypeRef value = IORegistryEntryCreateCFProperty(obj, CFSTR(kIOCalloutDeviceKey),
                                                          kCFAllocatorDefault, 0);
        char path[1024];
        if (value && CFGetTypeID(value) == CFStringGetTypeID() &&
            CFStringGetCString((CFStringRef)value, path, sizeof(path), kCFStringEncodingUTF8) &&
            !strncmp(path, "/dev/cu.", 8) && samsung(obj)) paths.push_back(path);
        if (value) CFRelease(value);
        IOObjectRelease(obj);
    }
    IOObjectRelease(it);
#endif
    return paths;
}

CDCTransport::~CDCTransport() { if (fd >= 0) close(fd); }

bool CDCTransport::connect(const std::string &path, bool readOnly) {
    traceHello = readOnly;
    awaitingHello = true;
    fd = open(path.c_str(), O_RDWR | O_NOCTTY | O_NONBLOCK | O_NOFOLLOW);
    if (fd < 0) { perror("CDC open"); return false; }
    termios t;
    if (fd >= FD_SETSIZE || !isatty(fd) || ioctl(fd, TIOCEXCL) < 0 || tcgetattr(fd, &t) != 0) {
        perror("CDC exclusive access"); return false;
    }
    cfmakeraw(&t);
    t.c_cflag &= ~(CSIZE | CSTOPB | PARENB | CRTSCTS);
#ifdef __APPLE__
    t.c_cflag &= ~(CDTR_IFLOW | CDSR_OFLOW | CCAR_OFLOW);
#endif
    t.c_cflag |= CLOCAL | CREAD | CS8;
    t.c_iflag &= ~(IXON | IXOFF | IXANY);
    t.c_cc[VMIN] = 0;
    t.c_cc[VTIME] = 0;
    if (cfsetspeed(&t, B115200) || tcsetattr(fd, TCSANOW, &t)) {
        perror("CDC termios"); return false;
    }
    if (readOnly) {
        // Mirror pySerial 3.5 open + the manual input/output reset sequence.
#ifndef ODIN_CDC_PTY_TEST
        int dtr = TIOCM_DTR, rts = TIOCM_RTS;
        if (ioctl(fd, TIOCMBIS, &dtr) < 0) { perror("CDC DTR"); return false; }
        if (ioctl(fd, TIOCMBIS, &rts) < 0) { perror("CDC RTS"); return false; }
#endif
        if (tcflush(fd, TCIFLUSH)) { perror("CDC open input reset"); return false; }
#ifndef ODIN_CDC_PTY_TEST
        sleep(1);
#endif
        if (tcflush(fd, TCIFLUSH) || tcflush(fd, TCOFLUSH)) {
            perror("CDC buffer reset"); return false;
        }
        puts("CDC read-only profile v2 (separate DTR/RTS and buffer resets)");
    } else {
#ifndef ODIN_CDC_PTY_TEST
        int lines = TIOCM_DTR | TIOCM_RTS;
        if (ioctl(fd, TIOCMBIS, &lines) < 0) { perror("CDC DTR/RTS"); return false; }
        sleep(1);
#endif
        if (tcflush(fd, TCIOFLUSH)) { perror("CDC initial flush"); return false; }
    }
    return true;
}

// Only query the driver after failure. A drained host queue is not a device ACK.
void CDCTransport::reportQueues() const {
    int rx = 0, tx = -1, lines = 0;
    if (ioctl(fd, FIONREAD, &rx) < 0) rx = -1;
#ifdef TIOCOUTQ
    if (ioctl(fd, TIOCOUTQ, &tx) < 0) tx = -1;
#endif
    bool known = ioctl(fd, TIOCMGET, &lines) == 0;
    fprintf(stderr, "CDC host queues RX=%d TX=%d DTR=%d RTS=%d (-1 unavailable)\n",
            rx, tx, known ? !!(lines & TIOCM_DTR) : -1, known ? !!(lines & TIOCM_RTS) : -1);
}

bool CDCTransport::quiet() const {
    int pending = 0;
    if (ioctl(fd, FIONREAD, &pending) < 0 || pending) {
        fprintf(stderr, "CDC unexpected input or disconnected port (%d pending)\n", pending);
        return false;
    }
    return true;
}

// POSIX stream, no synthetic bytes for libusb zero-length transfers.
// A single monotonic deadline per frame, including partial reads and writes.
bool CDCTransport::transfer(unsigned char *data, int size, int timeout, bool tx, bool hello) const {
    using namespace std::chrono;
    const auto start = steady_clock::now();
    const auto end = start + milliseconds(timeout);
    int done = 0;
    auto report = [&]() {
        if (!hello) return;
        long long ms = duration_cast<milliseconds>(steady_clock::now() - start).count();
        fprintf(stderr, "CDC hello %s %d/%d bytes in %lld ms", tx ? "TX" : "RX", done, size, ms);
        if (!tx && done > 0) {
            fprintf(stderr, " hex=");
            for (int i=0; i<done; ++i) fprintf(stderr, "%02x", data[i]);
        }
        fprintf(stderr, "\n");
        if (done < size) reportQueues();
    };
    while (done < size) {
        auto left = duration_cast<milliseconds>(end - steady_clock::now()).count();
        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(fd, &fds);
        timeval limit = {};
        limit.tv_sec = left / 1000;
        limit.tv_usec = (left % 1000) * 1000;
        int n = left > 0 ? select(fd+1, tx ? nullptr : &fds, tx ? &fds : nullptr, nullptr, &limit) : 0;
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) {
            if (n < 0) perror("CDC select");
            report();
            fprintf(stderr,"CDC %s %s (%d/%d bytes)\n",tx ? "TX" : "RX",
                    n == 0 ? "timeout" : "select failed", done, size);
            return false;
        }
        ssize_t count = tx ? write(fd, data+done, size-done) : read(fd, data+done, size-done);
        if (count < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (count <= 0) {
            if (count < 0) perror(tx ? "CDC write" : "CDC read");
            report();
            fprintf(stderr,"CDC I/O stopped at %d/%d\n",done,size);
            return false;
        }
        done += (int)count;
    }
    report();
    return true;
}

bool CDCTransport::send(unsigned char *data, int n, int timeout) const {
    if (!n) return true;
    return (n == 4 || quiet()) && transfer(data, n, timeout < 10000 ? 10000 : timeout, true, traceHello && n == 4 && !memcmp(data, "ODIN", 4));
}

int CDCTransport::receive(unsigned char *data, int n, int timeout) {
    if (!n) return 0;
    // A PIT may also end in a four-byte fragment. Only the first read is LOKE.
    const bool hello = n == 4 && awaitingHello;
    awaitingHello = false;
    const int deadline = hello ? 5000 : (timeout < 10000 ? 10000 : timeout);
    if (!transfer(data, n, deadline, false, traceHello && hello)) return -1;
    return n;
}
