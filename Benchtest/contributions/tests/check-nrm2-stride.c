/* Two real elements only. Allocate sparse, valid LP64 arrays one at a time.
 * Neither the public CBLAS starting offset nor the index of element 2 exceeds INT_MAX. */
#define _GNU_SOURCE
#include <assert.h>
#include <dlfcn.h>
#include <float.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/mman.h>
#ifdef DOUBLE
typedef double real;
#define P "d"
#define MAXIMUM DBL_MAX
#else
typedef float real;
#define P "s"
#define MAXIMUM FLT_MAX
#endif
typedef real (*fort)(int *,real *,int *);
typedef real (*cblas)(int,const real *,int);
int main(int argc,char **argv){
    assert(argc==2);
    void *h=dlopen(argv[1],RTLD_NOW|RTLD_LOCAL);
    assert(h);
    fort f=(fort)dlsym(h,P "nrm2_");
    cblas c=(cblas)dlsym(h,"cblas_" P "nrm2");
    assert(f && c);
    for(int rev=0;rev<2;rev++)for(int delta=-1;delta<=1;delta++){
        uint64_t gap=(UINT64_C(1)<<32)/(rev?3:sizeof(real))+delta;
        assert(gap<INT_MAX);
        int inc=rev?-(int)gap:(int)gap,n=2;
        size_t bytes=(gap+1)*sizeof(real);
        real *x=mmap(NULL,bytes,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS|MAP_NORESERVE,-1,0);
        if(x==MAP_FAILED){perror("sparse vector");return 77;}
        for(int huge=0;huge<2;huge++){
            real a=huge?(rev?MAXIMUM:0):3,b=huge?(rev?0:MAXIMUM):4;
            x[0]=a;x[gap]=b;
            real y=f(&n,x,&inc),z=c(n,x,inc);
            assert(n==2 && inc==(rev?-(int)gap:(int)gap) && a==x[0] && b==x[gap]);
            printf("%s,%d,%d,%d,%zu,%a,%a,%a\n",rev?"negative":"byte",delta,huge,inc,bytes,
                   (double)y,(double)z,huge?(double)MAXIMUM:5.);
        }
        assert(!munmap(x,bytes));
    }
    return dlclose(h)!=0;
}
