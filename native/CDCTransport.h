#pragma once
#include <string>
#include <vector>

namespace Heimdall {
class CDCTransport {
    int fd = -1;
    bool transfer(unsigned char *data, int size, int timeout, bool tx) const;
public:
    CDCTransport() = default;
    CDCTransport(const CDCTransport&) = delete;
    CDCTransport& operator=(const CDCTransport&) = delete;
    ~CDCTransport();
    static std::vector<std::string> discover();
    bool connect(const std::string &path);
    bool send(unsigned char *data, int size, int timeout) const;
    int receive(unsigned char *data, int size, int timeout) const;
    bool quiet() const;
};
int RunCDC(int argc, char **argv);
}
