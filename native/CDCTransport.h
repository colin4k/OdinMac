#pragma once
#include <string>
#include <vector>

namespace Heimdall {
class CDCTransport {
    int fd = -1;
    bool traceHello = false;
    bool awaitingHello = true;
    void reportQueues() const;
    bool transfer(unsigned char *data, int size, int timeout, bool tx, bool hello = false) const;
public:
    CDCTransport() = default;
    CDCTransport(const CDCTransport&) = delete;
    CDCTransport& operator=(const CDCTransport&) = delete;
    ~CDCTransport();
    static std::vector<std::string> discover();
    bool connect(const std::string &path, bool readOnly);
    bool send(unsigned char *data, int size, int timeout) const;
    int receive(unsigned char *data, int size, int timeout);
    bool quiet() const;
};
int RunCDC(int argc, char **argv);
}
