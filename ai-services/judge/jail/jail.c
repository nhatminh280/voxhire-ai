/*
 * jail: dựng sandbox (rlimit + oom_score_adj + no_new_privs + seccomp) rồi execve một chương trình không tin cậy.
 *
 *   jail --cpu-s N --as-mb N|0 --fsize-mb N --nofile N --stack-mb N --policy exec|compile
 *        [--result-fd N] [--report-fd N] -- <argv...>
 *
 * Mô hình tiến trình: `jail` (J) fork đúng một con (C). C tự đứng thành một nhóm tiến trình riêng, đặt giới hạn, nạp seccomp rồi
 * execve chương trình. J (tiến trình tin cậy, không bị seccomp) làm ba việc: báo pid của C cho runner (--report-fd, dòng
 * "pid N") để runner kill đúng nhóm của C mà J còn sống để thu xác; là subreaper để thu mọi tiến trình mồ côi của C (không có zombie
 * nào trôi lên PID 1 của container); và ghi `ru_maxrss` của C ("rss N") rồi thoát cùng trạng thái với C (C chết vì tín hiệu nào
 * thì J tự chết vì đúng tín hiệu đó). Vì sao không execve thẳng: `ru_maxrss` của tiến trình exec từ Popen mang theo RSS của
 * runner, nên đo trực tiếp báo `memory` oan khi runner đang giữ nhiều bộ nhớ; C fork từ J (RSS ~ 1 MB) nên số đo sạch.
 * J đặt PDEATHSIG (runner chết thì J chết, rồi C chết) và PR_SET_DUMPABLE=0 (ứng viên cùng uid không đọc /proc/<J>).
 *
 * Lỗi dựng jail: một dòng "jail: ..." ra stderr, exit 126.
 *
 * Chính sách seccomp: mặc định cho phép; chặn trả EPERM; kiến trúc lạ (kể cả x32 / int 0x80) → KILL_PROCESS.
 * Biên dịch: gcc -O2 -Wall -Wextra -o jail jail.c -lseccomp
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/sched.h>
#include <seccomp.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define EXIT_SETUP 126

struct cfg {
    long cpu_s, as_mb, fsize_mb, nofile, stack_mb;
    int compile; /* policy compile (chỉ g++/javac) hay exec */
    int result_fd, report_fd;
    char **argv; /* chương trình + đối số */
};

static void die(const char *fmt, ...) {
    char buf[512];
    va_list ap;
    int n;
    va_start(ap, fmt);
    n = vsnprintf(buf, sizeof buf - 2, fmt, ap);
    va_end(ap);
    if (n < 0) n = 0;
    if ((size_t)n > sizeof buf - 2) n = sizeof buf - 2;
    buf[n++] = '\n';
    if (write(2, buf, (size_t)n) < 0) { /* không còn chỗ báo */ }
    _exit(EXIT_SETUP);
}

static long num(const char *opt, const char *s, long lo, long hi) {
    char *end;
    long v;
    errno = 0;
    v = strtol(s, &end, 10);
    if (errno || end == s || *end != '\0' || v < lo || v > hi) die("jail: bad value for %s: '%s'", opt, s);
    return v;
}

static void parse(int argc, char **argv, struct cfg *c) {
    int i, have_policy = 0;
    unsigned seen = 0;
    c->cpu_s = c->as_mb = c->fsize_mb = c->nofile = c->stack_mb = -1;
    c->compile = 0;
    c->result_fd = c->report_fd = -1;
    c->argv = NULL;
    for (i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (strcmp(a, "--") == 0) {
            if (i + 1 >= argc) die("jail: no program after --");
            c->argv = &argv[i + 1];
            break;
        }
        if (i + 1 >= argc) die("jail: option %s needs a value", a);
        if (strcmp(a, "--cpu-s") == 0) { c->cpu_s = num(a, argv[++i], 1, 86400); seen |= 1; }
        else if (strcmp(a, "--as-mb") == 0) { c->as_mb = num(a, argv[++i], 0, 1 << 20); seen |= 2; }
        else if (strcmp(a, "--fsize-mb") == 0) { c->fsize_mb = num(a, argv[++i], 0, 1 << 20); seen |= 4; }
        else if (strcmp(a, "--nofile") == 0) { c->nofile = num(a, argv[++i], 1, 1 << 20); seen |= 8; }
        else if (strcmp(a, "--stack-mb") == 0) { c->stack_mb = num(a, argv[++i], 1, 1 << 20); seen |= 16; }
        else if (strcmp(a, "--policy") == 0) {
            const char *p = argv[++i];
            if (strcmp(p, "exec") == 0) c->compile = 0;
            else if (strcmp(p, "compile") == 0) c->compile = 1;
            else die("jail: bad policy '%s' (exec|compile)", p);
            have_policy = 1;
        }
        else if (strcmp(a, "--result-fd") == 0) c->result_fd = (int)num(a, argv[++i], 3, 1023);
        else if (strcmp(a, "--report-fd") == 0) c->report_fd = (int)num(a, argv[++i], 3, 1023);
        else die("jail: unknown option %s", a);
    }
    if (!c->argv) die("jail: missing -- <program>");
    if (seen != 31 || !have_policy) die("jail: missing required option (--cpu-s --as-mb --fsize-mb --nofile --stack-mb --policy)");
    if (c->result_fd >= 0 && c->result_fd == c->report_fd) die("jail: --result-fd and --report-fd must differ");
    if (c->result_fd >= 0 && fcntl(c->result_fd, F_GETFD) < 0) die("jail: --result-fd %d is not open", c->result_fd);
    if (c->report_fd >= 0 && fcntl(c->report_fd, F_GETFD) < 0) die("jail: --report-fd %d is not open", c->report_fd);
}

static void set_limit(int res, const char *name, rlim_t soft, rlim_t hard) {
    struct rlimit r = {soft, hard};
    if (setrlimit(res, &r) < 0) die("jail: setrlimit %s: %s", name, strerror(errno));
}

static void apply_rlimits(const struct cfg *c) {
    /* CPU: soft → SIGXCPU; hard = soft + 1 để SIGKILL nếu chương trình bắt/bỏ qua SIGXCPU. */
    set_limit(RLIMIT_CPU, "CPU", (rlim_t)c->cpu_s, (rlim_t)c->cpu_s + 1);
    if (c->as_mb > 0) set_limit(RLIMIT_AS, "AS", (rlim_t)c->as_mb << 20, (rlim_t)c->as_mb << 20);
    set_limit(RLIMIT_FSIZE, "FSIZE", (rlim_t)c->fsize_mb << 20, (rlim_t)c->fsize_mb << 20);
    set_limit(RLIMIT_NOFILE, "NOFILE", (rlim_t)c->nofile, (rlim_t)c->nofile);
    set_limit(RLIMIT_STACK, "STACK", (rlim_t)c->stack_mb << 20, (rlim_t)c->stack_mb << 20);
    set_limit(RLIMIT_CORE, "CORE", 0, 0);
}

static void set_oom_score_adj(void) {
    int fd = open("/proc/self/oom_score_adj", O_WRONLY | O_CLOEXEC);
    if (fd < 0) die("jail: open oom_score_adj: %s", strerror(errno));
    if (write(fd, "1000", 4) != 4) die("jail: write oom_score_adj: %s", strerror(errno));
    close(fd);
}

/* Chỉ giữ fd 0-2 (và 3 = pipe kết quả nếu có); đóng hết phần còn lại. */
static void close_fds(const struct cfg *c) {
    unsigned first = 3;
    if (c->result_fd >= 0) {
        if (c->result_fd != 3 && dup2(c->result_fd, 3) < 0) die("jail: dup2 result fd: %s", strerror(errno));
        first = 4;
    }
#ifdef SYS_close_range
    if (syscall(SYS_close_range, first, ~0U, 0) == 0) return;
#endif
    {
        long max = sysconf(_SC_OPEN_MAX);
        long fd;
        if (max < 0 || max > 65536) max = 65536;
        for (fd = first; fd < max; fd++) close((int)fd);
    }
}

/* ---- seccomp ----------------------------------------------------------------------------------------------------- */

/*
 * Một mục của danh sách chặn. `fallback`: số syscall (asm-generic, giống nhau trên mọi kiến trúc) dùng khi libseccomp quá cũ chưa
 * biết tên nhưng kernel có; -1 = tên chỉ có trên vài kiến trúc (fork, chmod... của x86), bỏ qua nếu kiến trúc này không có; 0 = bắt buộc
 * phải resolve được, nếu không jail không chạy. Không bao giờ bỏ im lặng một tên mà kernel có.
 */
struct sc {
    const char *name;
    int fallback;
};

static int resolve_sc(const struct sc *e) {
    int nr = seccomp_syscall_resolve_name(e->name);
    if (nr != __NR_SCMP_ERROR) return nr;
    if (e->fallback > 0) return e->fallback;
    if (e->fallback < 0) return -1;
    die("jail: seccomp: unknown syscall %s", e->name);
    return -1;
}

static int resolve(const char *name) {
    struct sc e = {name, 0};
    return resolve_sc(&e);
}

static void deny_sc(scmp_filter_ctx ctx, const struct sc *e, int err) {
    int nr = resolve_sc(e);
    if (nr < 0) return; /* không có trên kiến trúc này */
    if (seccomp_rule_add(ctx, SCMP_ACT_ERRNO(err), nr, 0) < 0) die("jail: seccomp: rule %s failed", e->name);
}

static void deny(scmp_filter_ctx ctx, const char *name, int err) {
    struct sc e = {name, 0};
    deny_sc(ctx, &e, err);
}

static void deny_if(scmp_filter_ctx ctx, int nr, const struct scmp_arg_cmp cmp, const char *name) {
    if (seccomp_rule_add(ctx, SCMP_ACT_ERRNO(EPERM), nr, 1, cmp) < 0) die("jail: seccomp: rule %s failed", name);
}

/*
 * Chặn syscall `name` trừ khi 32 bit thấp của đối số `arg` thuộc `allowed[0..n)` (các giá trị phân biệt). libseccomp không cho
 * hai so sánh trên cùng một đối số trong một rule và coi rule "cho phép" trùng hành động mặc định là thừa, nên dựng phần bù bằng
 * trie bit (cao → thấp): mỗi nhánh con không chứa giá trị cho phép nào thành một rule MASKED_EQ theo tiền tố. Tối đa 32 rule
 * cho mỗi giá trị; chỉ so 32 bit thấp (kernel cũng cắt pid_t về 32 bit) nên bit cao rác không làm lọt cũng không làm chặn nhầm.
 */
static void deny_unless_low32(scmp_filter_ctx ctx, const char *name, unsigned arg, const uint32_t *cur, int ncur,
                              uint32_t prefix, int depth) {
    int bit, b, i;
    if (depth == 32) return;
    bit = 31 - depth;
    for (b = 0; b < 2; b++) {
        uint32_t sub[4];
        int ns = 0;
        uint32_t cp = prefix | ((uint32_t)b << bit);
        for (i = 0; i < ncur; i++)
            if (((cur[i] >> bit) & 1u) == (uint32_t)b) sub[ns++] = cur[i];
        if (ns == 0)
            deny_if(ctx, resolve(name),
                    SCMP_CMP(arg, SCMP_CMP_MASKED_EQ, (uint64_t)(0xFFFFFFFFu << bit), (uint64_t)cp), name);
        else
            deny_unless_low32(ctx, name, arg, sub, ns, cp, depth + 1);
    }
}

/* Chặn các giá trị `cmd` (đối số `arg`, so 32 bit thấp) của một syscall đa năng như fcntl / ioctl. */
static void deny_cmds(scmp_filter_ctx ctx, const char *name, unsigned arg, const uint32_t *cmds, size_t n) {
    size_t i;
    for (i = 0; i < n; i++) deny_if(ctx, resolve(name), SCMP_CMP(arg, SCMP_CMP_MASKED_EQ, 0xFFFFFFFFu, cmds[i]), name);
}

static void load_seccomp(const struct cfg *c) {
    /* Chặn trong mọi policy. */
    static const struct sc always[] = {
        /* mạng và IPC (socketpair chỉ mở cho AF_UNIX, xem dưới) */
        {"socket", 0},
        /* đọc/ghi bộ nhớ hay gắn vào tiến trình khác */
        {"ptrace", 0}, {"process_vm_readv", 0}, {"process_vm_writev", 0}, {"kcmp", 0},
        /* thoát nhóm / phiên của runner */
        {"setsid", 0}, {"setpgid", 0},
        /* filesystem và namespace (API mount mới và open_by_handle_at cũng cần cap, chặn cho chắc) */
        {"mount", 0}, {"umount2", 0}, {"unshare", 0}, {"setns", 0}, {"pivot_root", 0}, {"chroot", 0},
        {"open_tree", 428}, {"move_mount", 429}, {"fsopen", 430}, {"fsconfig", 431}, {"fsmount", 432}, {"fspick", 433},
        {"mount_setattr", 442}, {"open_by_handle_at", 0},
        /* mặt tấn công kernel */
        {"keyctl", 0}, {"add_key", 0}, {"request_key", 0}, {"bpf", 0}, {"perf_event_open", 0}, {"userfaultfd", 0},
        {"io_uring_setup", 425}, {"io_uring_enter", 426}, {"io_uring_register", 427},
        /* tín hiệu tới tiến trình khác qua pidfd; tkill không kiểm tgid được */
        {"pidfd_open", 434}, {"pidfd_send_signal", 424}, {"pidfd_getfd", 438}, {"tkill", 0},
        /* trạng thái sống lâu hơn job và nối các bài nộp với nhau: SysV IPC, hàng đợi POSIX (không cần /dev/mqueue) */
        {"shmget", 0}, {"msgget", 0}, {"semget", 0}, {"mq_open", 0},
        /* mức ưu tiên I/O của tiến trình khác cùng uid */
        {"ioprio_set", 0},
    };
    /* Chỉ policy exec: đổi quyền / chủ / xattr. g++, ld, javac cần chmod file đầu ra nên policy compile giữ. */
    static const struct sc exec_only[] = {
        {"chmod", -1}, {"fchmod", 0}, {"fchmodat", 0}, {"fchmodat2", 452}, {"chown", -1}, {"fchown", 0}, {"fchownat", 0},
        {"lchown", -1}, {"setxattr", 0}, {"lsetxattr", 0}, {"fsetxattr", 0}, {"removexattr", 0}, {"lremovexattr", 0},
        {"fremovexattr", 0}, {"setxattrat", 463}, {"removexattrat", 466},
    };
    /* fcntl: F_SETOWN=8, F_SETSIG=10, F_SETOWN_EX=15 (chủ sở hữu và tín hiệu của SIGIO/SIGURG). */
    static const uint32_t fcntl_bad[] = {8, 10, 15};
    /* ioctl: FIOSETOWN=0x8901, SIOCSPGRP=0x8902 (cùng việc với F_SETOWN), FIOASYNC=0x5452 (bật SIGIO). */
    static const uint32_t ioctl_bad[] = {0x8901, 0x8902, 0x5452};
    static const unsigned long newflags[] = {CLONE_NEWNS,  CLONE_NEWCGROUP, CLONE_NEWUTS, CLONE_NEWIPC,
                                             CLONE_NEWUSER, CLONE_NEWPID,    CLONE_NEWNET};
    uint32_t self = (uint32_t)getpid();
    uint32_t kill_ok[3] = {0, self, (uint32_t)(-(int32_t)self)};
    uint32_t self_only[1] = {self};
    uint32_t pid_ok[2] = {0, self};
    uint32_t prio_process[1] = {0}; /* PRIO_PROCESS */
    uint32_t af_unix[1] = {AF_UNIX};
    scmp_filter_ctx ctx;
    size_t i;

    ctx = seccomp_init(SCMP_ACT_ALLOW);
    if (!ctx) die("jail: seccomp_init failed");
    if (seccomp_attr_set(ctx, SCMP_FLTATR_ACT_BADARCH, SCMP_ACT_KILL_PROCESS) < 0) die("jail: seccomp: set badarch action failed");

    for (i = 0; i < sizeof always / sizeof always[0]; i++) deny_sc(ctx, &always[i], EPERM);

    /*
     * Mở đúng một chỗ: socketpair(AF_UNIX, ...). JDK 17 (sun.nio.ch.FileDispatcherImpl.<clinit>) tạo một cặp AF_UNIX để làm
     * "preClose fd" ngay lần đầu mở bất kỳ FileChannel nào (javac ghi file, Files.newBufferedWriter, ...); thiếu nó JVM ném
     * NoClassDefFoundError / IOException "Operation not permitted". Cặp này không tên, chỉ nối hai đầu của chính tiến trình:
     * không với tới mạng, không với tới tiến trình khác (socket() vẫn bị chặn nên không tạo được socket nào khác).
     */
    deny_unless_low32(ctx, "socketpair", 0, af_unix, 1, 0, 0);

    /* Tín hiệu chỉ tới chính mình. kill: pid ∈ {0, self, -self}; còn lại chỉ tgid = self. */
    deny_unless_low32(ctx, "kill", 0, kill_ok, 3, 0, 0);
    deny_unless_low32(ctx, "tgkill", 0, self_only, 1, 0, 0);
    deny_unless_low32(ctx, "rt_sigqueueinfo", 0, self_only, 1, 0, 0);
    deny_unless_low32(ctx, "rt_tgsigqueueinfo", 0, self_only, 1, 0, 0);

    /*
     * SIGIO / SIGURG / F_SETSIG: kernel gửi tín hiệu cho chủ sở hữu của fd chỉ kiểm uid (sigio_perm), không qua bộ lọc kill, nên
     * `F_SETOWN <pid runner>` + O_ASYNC + ghi vào pipe là giết được runner (F_SETSIG còn chọn được SIGKILL). Chặn việc đặt chủ sở hữu
     * và tín hiệu; O_ASYNC / FIOASYNC chặn thêm cho chắc (không có chủ sở hữu thì SIGIO không đi đâu).
     */
    deny_cmds(ctx, "fcntl", 1, fcntl_bad, sizeof fcntl_bad / sizeof fcntl_bad[0]);
    deny_cmds(ctx, "ioctl", 1, ioctl_bad, sizeof ioctl_bad / sizeof ioctl_bad[0]);
    if (seccomp_rule_add(ctx, SCMP_ACT_ERRNO(EPERM), resolve("fcntl"), 2, SCMP_CMP(1, SCMP_CMP_MASKED_EQ, 0xFFFFFFFFu, F_SETFL),
                         SCMP_CMP(2, SCMP_CMP_MASKED_EQ, O_ASYNC, O_ASYNC)) < 0)
        die("jail: seccomp: rule fcntl(F_SETFL, O_ASYNC) failed");

    /*
     * Tác động lên tiến trình khác CÙNG UID (runner, J, ứng viên khác) mà không cần capability và không hoàn tác được: hạ giới hạn
     * (prlimit64), đổi nice / lịch / affinity. Chỉ cho lên chính mình (pid 0 hoặc self); setpriority chỉ PRIO_PROCESS
     * (PRIO_PGRP / PRIO_USER chạm cả nhóm / mọi tiến trình của uid).
     */
    deny_unless_low32(ctx, "prlimit64", 0, pid_ok, 2, 0, 0);
    deny_unless_low32(ctx, "sched_setaffinity", 0, pid_ok, 2, 0, 0);
    deny_unless_low32(ctx, "sched_setscheduler", 0, pid_ok, 2, 0, 0);
    deny_unless_low32(ctx, "sched_setparam", 0, pid_ok, 2, 0, 0);
    deny_unless_low32(ctx, "sched_setattr", 0, pid_ok, 2, 0, 0);
    deny_unless_low32(ctx, "setpriority", 0, prio_process, 1, 0, 0);
    deny_unless_low32(ctx, "setpriority", 1, pid_ok, 2, 0, 0);

    /* Ứng viên không được tắt PDEATHSIG của chính nó (không có con để dùng, nhưng không để lại cửa). */
    deny_if(ctx, resolve("prctl"), SCMP_CMP(0, SCMP_CMP_MASKED_EQ, 0xFFFFFFFFu, 1 /* PR_SET_PDEATHSIG */), "prctl");

    /* glibc lùi về clone khi clone3 trả ENOSYS (cờ của clone3 nằm trong struct, seccomp không đọc được). */
    deny(ctx, "clone3", ENOSYS);
    if (c->compile) {
        /* g++/javac cần tạo tiến trình, nhưng không cho namespace mới. */
        for (i = 0; i < sizeof newflags / sizeof newflags[0]; i++)
            deny_if(ctx, resolve("clone"), SCMP_CMP(0, SCMP_CMP_MASKED_EQ, newflags[i], newflags[i]), "clone");
    } else {
        struct sc fork_ = {"fork", -1}, vfork_ = {"vfork", -1};
        deny_sc(ctx, &fork_, EPERM);
        deny_sc(ctx, &vfork_, EPERM);
        /* clone chỉ để tạo thread: bắt buộc có CLONE_THREAD */
        deny_if(ctx, resolve("clone"), SCMP_CMP(0, SCMP_CMP_MASKED_EQ, CLONE_THREAD, 0), "clone");
        for (i = 0; i < sizeof exec_only / sizeof exec_only[0]; i++) deny_sc(ctx, &exec_only[i], EPERM);
    }

    if (seccomp_load(ctx) < 0) die("jail: seccomp_load failed");
    seccomp_release(ctx);
}

/* ---- C: dựng sandbox rồi exec -------------------------------------------------------------------------------------- */

static void child(const struct cfg *c, pid_t jail_pid) {
    if (setpgid(0, 0) < 0) die("jail: setpgid: %s", strerror(errno)); /* nhóm riêng của C: kill(0)/kill(-self) chỉ chạm C và con cháu */
    if (prctl(PR_SET_PDEATHSIG, SIGKILL) < 0) die("jail: PDEATHSIG: %s", strerror(errno));
    if (getppid() != jail_pid) _exit(EXIT_SETUP); /* J đã chết trước khi PDEATHSIG kịp có hiệu lực */
    if (prctl(PR_SET_DUMPABLE, 1) < 0) die("jail: DUMPABLE: %s", strerror(errno)); /* J đặt 0; C cần ghi /proc/self */
    apply_rlimits(c);
    set_oom_score_adj();
    close_fds(c);
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) < 0) die("jail: NO_NEW_PRIVS: %s", strerror(errno));
    load_seccomp(c);
    execvp(c->argv[0], c->argv);
    die("jail: exec %s: %s", c->argv[0], strerror(errno));
}

static void report(int fd, const char *key, long v) {
    char buf[48];
    int n;
    if (fd < 0) return;
    n = snprintf(buf, sizeof buf, "%s %ld\n", key, v);
    if (n > 0 && write(fd, buf, (size_t)n) < 0) { /* runner dùng cách dự phòng */ }
}

int main(int argc, char **argv) {
    struct cfg c;
    pid_t parent = getppid(), jail_pid = getpid(), pid;
    int status = 0, st, reaped = 0;
    struct rusage ru, cru;
    parse(argc, argv, &c);

    if (prctl(PR_SET_PDEATHSIG, SIGKILL) < 0) die("jail: PDEATHSIG: %s", strerror(errno));
    if (getppid() != parent) _exit(EXIT_SETUP);
    set_limit(RLIMIT_CORE, "CORE", 0, 0);
    if (prctl(PR_SET_DUMPABLE, 0) < 0) die("jail: DUMPABLE: %s", strerror(errno)); /* /proc/<J> thuộc root, ứng viên không đọc */
    if (prctl(PR_SET_CHILD_SUBREAPER, 1) < 0) die("jail: SUBREAPER: %s", strerror(errno));

    pid = fork();
    if (pid < 0) die("jail: fork: %s", strerror(errno));
    if (pid == 0) child(&c, jail_pid);
    setpgid(pid, pid); /* trùng với setpgid của C: ai tới trước thì thắng, tránh khoảng hở */
    report(c.report_fd, "pid", (long)pid);

    if (c.result_fd >= 0) close(c.result_fd); /* chỉ C cần đầu ghi của pipe kết quả */
    memset(&cru, 0, sizeof cru);
    for (;;) { /* thu C và mọi tiến trình mồ côi cho tới khi hết con */
        pid_t w = wait4(-1, &st, 0, &ru);
        if (w < 0) {
            if (errno == EINTR) continue;
            if (errno == ECHILD) break;
            die("jail: wait4: %s", strerror(errno));
        }
        if (w == pid) {
            status = st;
            cru = ru;
            reaped = 1;
        }
    }
    if (!reaped) die("jail: lost the child");
    report(c.report_fd, "rss", (long)cru.ru_maxrss);
    if (WIFSIGNALED(status)) {
        int sig = WTERMSIG(status);
        sigset_t all;
        signal(sig, SIG_DFL);
        sigemptyset(&all);
        sigaddset(&all, sig);
        sigprocmask(SIG_UNBLOCK, &all, NULL);
        raise(sig);
        _exit(128 + sig);
    }
    _exit(WIFEXITED(status) ? WEXITSTATUS(status) : EXIT_SETUP);
}
