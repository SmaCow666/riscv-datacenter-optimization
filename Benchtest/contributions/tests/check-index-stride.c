/* Standalone reproducer: cc -O2 row.c -ldl -o row, then ./row /path/to/libopenblas.so.0
 * Run on RV64 Linux. Uses one sparse virtual mapping at a time (up to 33 GiB).
 * A column-major matrix row is a vector whose increment is the leading dimension.
 */
#define _GNU_SOURCE
#include <assert.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>

#define ROW_CHECK(OP, T, CT, NC) do {                                           \
    int (*f)(int *, T *, int *)=dlsym(lib,#OP "_");                             \
    size_t (*c)(int, CT *, int)=dlsym(lib,"cblas_" #OP);                         \
    assert(f && c);                                                             \
    for(int d=-1;d<=1;++d) {                                                    \
        int n=65537, lda=65536/(NC)+d, nn=n, inc=lda;                           \
        size_t last=(size_t)(n-1)*lda*(NC);                                     \
        size_t bytes=(size_t)n*lda*(NC)*sizeof(T);                              \
        T *a=mmap(NULL,bytes,PROT_READ|PROT_WRITE,                               \
                  MAP_PRIVATE|MAP_ANONYMOUS|MAP_NORESERVE,-1,0);                 \
        if(a==MAP_FAILED) {perror("mmap"); return 77;}                          \
        a[last]=-7;                                                             \
        int fi=f(&nn,a,&inc);                                                   \
        size_t ci=c(n,a,lda);                                                   \
        assert(nn==n && inc==lda && a[last]==-7 && a[0]==0);                    \
        printf(#OP ",%d,%d,%zu,%zu,%d,%zu\n",n,lda,(size_t)lda*(NC)*sizeof(T), \
               last,fi,ci);                                                     \
        errors+=(fi!=n || ci!=(size_t)n-1);                                     \
        if(munmap(a,bytes)!=0) {perror("munmap"); return 77;}                   \
    }                                                                           \
} while(0)

int main(int argc,char **argv) {
    if(argc!=2) return 2;
    void *lib=dlopen(argv[1],RTLD_NOW|RTLD_LOCAL);
    if(!lib){fprintf(stderr,"%s\n",dlerror());return 2;}
    int errors=0;
    puts("op,n,lda,byte_stride,final_offset,f,c");
    ROW_CHECK(isamax,float,float,1);
    ROW_CHECK(idamax,double,double,1);
    ROW_CHECK(icamax,float,void,2);
    ROW_CHECK(izamax,double,void,2);
    dlclose(lib);
    return errors!=0;
}
