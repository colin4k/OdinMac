// Explicit commands only. Never resume or change transports within a transaction.
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <memory>
#include <set>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include "CDCTransport.h"
#include "BridgeManager.h"
#include "TotalBytesPacket.h"
#include "SessionSetupResponse.h"

using namespace Heimdall;
using std::string;
using Bytes = std::vector<unsigned char>;

namespace {
unsigned int word(const unsigned char *p) {
    return unsigned(p[0]) | unsigned(p[1]) << 8 | unsigned(p[2]) << 16 | unsigned(p[3]) << 24;
}
string field(const unsigned char *p) {
    size_t n = 0;
    for (; n < 32 && p[n]; ++n)
        if (p[n] < 32 || p[n] > 126) return "";
    return string((const char*)p, n);
}
bool valid(const Bytes &b) {
    if (b.size() < 160 || b.size() > 1048576 || word(b.data()) != 0x12349876) return false;
    unsigned count = word(b.data()+4);
    if (!count || count > (b.size()-28)/132) return false;
    for (unsigned i=0; i<count; ++i)
        if (!field(b.data()+28+132*i+36).empty()) return true;
    return false;
}

struct Image {
    string name;
    std::shared_ptr<FILE> file;
    unsigned id, device;
    off_t size;
};
using Images = std::vector<Image>;

std::shared_ptr<FILE> regular(const char *path, off_t &size) {
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    struct stat info;
    if (fd < 0) return {};
    if (!fstat(fd, &info) && S_ISREG(info.st_mode) && info.st_size > 0) {
        size = info.st_size;
        if (FILE *f = fdopen(fd,"rb")) return std::shared_ptr<FILE>(f,fclose);
    }
    close(fd);
    return {};
}

// Arguments after the reference PIT are NAME / decompressed-file pairs.
// Match both the target and the filename. No keyword guesses or last-wins.
bool plan(int argc, char **argv, Bytes &pit, Images &images, unsigned long long &total) {
    off_t size;
    auto f = regular(argv[0],size);
    if (!f || size > 1048576) return false;
    pit.resize(size);
    if (fread(pit.data(),1,size,f.get()) != pit.size() || !valid(pit)) return false;
    std::set<string> names;
    std::set<unsigned> ids;
    for (int i=1; i<argc; i+=2) {
        string name(argv[i]), path(argv[i+1]);
        string base = path.substr(path.rfind('/')+1);
        const unsigned char *entry = nullptr;
        for (unsigned j=0; j<word(pit.data()+4); ++j) {
            auto p = pit.data()+28+j*132;
            if (field(p+36) == name) {
                if (entry) return false;
                entry = p;
            }
        }
        if (!entry || name.empty() || word(entry) != 0 || field(entry+68) != base ||
            base.empty() || name == "PIT" || name == "EFS" || name == "RPMB" ||
            !names.insert(name).second || !ids.insert(word(entry+8)).second) return false;
        auto image = regular(path.c_str(), size);
        if (!image || size > (1LL<<36) || total > (1ULL<<40)-size) return false;
        unsigned char header[4];
        if (fread(header,1,4,image.get()) != 4 || word(header) == 0x184d2204 ||
            word(header) == 0x184c2102 || fseeko(image.get(),0,SEEK_SET)) return false;
        images.push_back({name,image,word(entry+8),word(entry+4),size});
        total += size;
        printf("PLAN %s -> %s [%u] %lld bytes\n",base.c_str(),name.c_str(),
               word(entry+8),(long long)size);
    }
    printf("PLAN total %llu bytes\n", total);
    return !images.empty();
}

bool readPIT(BridgeManager &bridge, Bytes &pit) {
    unsigned char *p = nullptr;
    int n = bridge.DownloadPitFile(&p);
    std::unique_ptr<unsigned char[]> owner(p);
    if (n <= 0 || !p) return false;
    pit.assign(p,p+n);
    if (!valid(pit)) return false;
    printf("CDC PIT validated: %u entries, %d bytes\n",word(p+4),n);
    return true;
}

bool store(const char *path, const Bytes &pit) {
    int fd = open(path,O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW,0600);
    if (fd < 0) return false;
    bool ok = write(fd,pit.data(),pit.size()) == (ssize_t)pit.size();
    if (close(fd)) ok = false;
    if (!ok) unlink(path);
    return ok;
}

int fail(const char *text) {
    fprintf(stderr,"CDC ERROR: %s\n",text);
    return 1;
}
}

int Heimdall::RunCDC(int argc, char **argv) {
    setvbuf(stdout,nullptr,_IOLBF,0);
    const string mode = argc >= 3 ? argv[2] : "";
    if (mode == "version" && argc == 3) {
#ifdef ODIN_CDC_PTY_TEST
        puts("odinmac-cdc/1-pty-test");
#else
        puts("odinmac-cdc/1");
#endif
        return 0;
    }
    const bool writeMode = mode == "flash";
    const bool check = mode == "check";
    const bool dump = mode == "download-pit";
    Bytes ref, pit;
    Images images;
    unsigned long long total = 0;
    if (writeMode || check) {
        int start = writeMode ? 4 : 3;
        if (argc < start+3 || (argc-start)%2 != 1 ||
            (writeMode && strcmp(argv[3],"--confirm-experimental-write")))
            return fail("Expected reference PIT followed by partition/file pairs. Explicit confirmation required for flash.");
        if (!plan(argc-start,argv+start,ref,images,total))
            return fail("Invalid PIT, duplicate/unsupported partition, compressed image or filename mismatch.");
        if (check) { puts("CDC OK check"); return 0; }
    } else if (!(dump && argc == 4) && !(argc == 3 &&
               (mode == "detect" || mode == "handshake" || mode == "session")))
        return fail("Use cdc detect | handshake | session | download-pit NEW_FILE | check PIT NAME IMAGE ...");

    auto ports = CDCTransport::discover();
    if (ports.empty()) return fail("No Samsung 04e8:685d CDC callout found.");
    if (ports.size() != 1) return fail("Disconnect other Samsung devices.");
    printf("CDC %s (115200 8N1)\n",ports[0].c_str());
    if (mode == "detect") { puts("CDC OK detect"); return 0; }

    CDCTransport port;
    if (!port.connect(ports[0], !writeMode)) return fail("Cannot open serial port.");
    if (CDCTransport::discover() != ports) return fail("USB device changed while opening.");
    BridgeManager bridge(true, &port);
    if (bridge.Initialise(false) != BridgeManager::kInitialiseSucceeded) {
        if (CDCTransport::discover() != ports)
            return fail("Port disappeared or changed during handshake. Check USB connection.");
        return fail("No LOKE. Re-enter Download Mode before testing again.");
    }
    puts("CDC ODIN -> LOKE");
    if (!port.quiet()) return fail("Extra data after handshake.");
    if (mode != "handshake") {
        if (!bridge.BeginSession()) return fail("Begin session failed.");
        if (writeMode || dump) {
            if (!readPIT(bridge,pit)) return fail("PIT transfer or validation failed.");
        }
        if (writeMode) {
            const auto version = bridge.SessionInfo() >> 16;
            if (pit != ref || version < 2 || version > 5) {
                bridge.EndSession(false);
                return fail("PIT mismatch or unsupported session. No images sent.");
            }
            TotalBytesPacket bytes(total);
            SessionSetupResponse ack;
            if (!bridge.SendPacket(&bytes) || !bridge.ReceivePacket(&ack) || ack.GetResult())
                return fail("Transfer length rejected.");
            for (const auto &item : images) {
                struct stat st;
                if (fstat(fileno(item.file.get()),&st) || st.st_size != item.size)
                    return fail("Image size changed.");
                printf("Uploading %s\n",item.name.c_str());
                if (!bridge.SendFile(item.file.get(),0,item.device,item.id))
                    return fail("Transfer interrupted. No resume or retry.");
                printf("%s upload successful\n",item.name.c_str());
            }
        }
        if (!bridge.EndSession(false) || !port.quiet()) return fail("Missing final confirmation.");
        if (dump && !store(argv[3],pit)) return fail("Cannot create PIT file. Use a new path.");
    }
    printf("CDC OK %s\n",mode.c_str());
    return 0;
}
