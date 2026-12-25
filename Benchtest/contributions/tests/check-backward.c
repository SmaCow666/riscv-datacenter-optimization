/* Extended from the preceding backward-check.c. The independent scalar
 * recurrence is retained. P is a public control; only A-D are timed. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <float.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef int (*leaf)(size_t, size_t, const double *, size_t, const double *,
                    size_t, const double *, double *);
static void (*gemv)(const char *,const int *,const int *,const double *,const double *,
                    const int *,const double *,const int *,const double *,double *,const int *);
static void (*trsv)(const char *,const char *,const char *,const int *,
                    const double *,const int *,double *,const int *);
static leaf candidates[4];

struct shape { int n, m, calls; };
static const struct shape shapes[] = {
#include "shapes.h"
};
#define COUNT(a) (sizeof(a) / sizeof(a[0]))
struct block {
  int n, m, ld;
  double upper[35*32], a[35*80], x[80], y[32];
};

static void *resolve(void *lib, const char *name) {
  void *fn = dlsym(lib, name);
  if (!fn) { fprintf(stderr,"%s\n",dlerror()); exit(2); }
  return fn;
}

static void init(struct block *b, int n, int m, int pad, int edge) {
  b->n=n; b->m=m; b->ld=n+pad;
  const int ld=b->ld;
  for (int j=0;j<m;++j) {
    b->x[j]=((j*3+1)%11-5)*0x1.0543p-4;
    for (int i=0;i<ld;++i)
      b->a[ld*j+i]=i<n ? ((j+i*7)%17-8)*0x1.0123p-6 : NAN;
  }
  for (int j=0;j<n;++j) {
    b->y[j]=((j*13+4)%19-9)*0x1.0876p-5;
    for (int i=0;i<ld;++i)
      b->upper[ld*j+i]=i<j ? ((j*13+i)%21-10)*0x1.0765p-8 :
                         i==j ? 0x1.03p+0+j*0.125 : NAN;
  }
  const int last=n-1, diag=last*ld+last;
  if (edge==1 || edge==2) {
    for (int j=0;j<m;++j) b->a[ld*j+last]=0.0;
    b->y[last]=edge==1 ? -0.0 : 0.0;
    b->upper[last*ld]=INFINITY;  /* Zero pivot skips this coefficient. */
  }
  if (edge==3) { b->x[0]=0; b->a[0]=INFINITY; }
  if (edge==4) { b->x[0]=2; b->a[last]=DBL_MAX; b->y[last]=DBL_MAX; }
  if (edge==5) b->upper[diag]=0;
  if (edge==6) b->upper[diag]=DBL_MIN;
  if (edge==7) {
    uint64_t snan=UINT64_C(0x7ff0000000000001);
    memcpy(b->x,&snan,sizeof(snan));
  }
  if (edge==8) { b->x[0]=0.5; b->a[last]=0x1p-1074; b->y[last]=0; }
}

__attribute__((noinline))
static void reference(const struct block *b, double *y) {
  for (int j=0;j<b->m;++j)
    for (int i=0;i<b->n;++i)
      y[i]=fma(-b->x[j],b->a[b->ld*j+i],y[i]);
  for (int j=b->n-1;j>=0;--j) {
    y[j]/=b->upper[b->ld*j+j];
    if (y[j]!=0)
      for (int i=0;i<j;++i)
        y[i]=fma(-y[j],b->upper[b->ld*j+i],y[i]);
  }
}

static inline int execute(char role,const struct block *b,double *y) {
  const int n=b->n,m=b->m,ld=b->ld,inc=1;
  const double one=1,neg=-1;
  if (role!='P') {
    int small=n>=2 && n<=8 && m<=64;
    int wide=n>=2 && n<=32 && m<=80 && n*m<=2048;
    int expected=(role=='A'||role=='C')?small:wide;
    int hit=candidates[role-'A'](n,m,b->upper,ld,b->a,ld,b->x,y);
    if (hit!=expected) abort();
    if (hit) return 1;
  }
  gemv("N",&n,&m,&neg,b->a,&ld,b->x,&inc,&one,y,&inc);
  trsv("U","N","N",&n,b->upper,&ld,y,&inc);
  return 0;
}

static void reset_fp(unsigned mode) {
  __asm__ volatile("csrw frm,%0\n\tcsrw fflags,zero"::"r"(mode):"memory");
}
static unsigned flags(void) {
  unsigned code;
  __asm__ volatile("csrr %0,fflags":"=r"(code)::"memory");
  return code;
}

static unsigned checked, declined, errors;
static void one_case(int n,int m,int padding,int edge,unsigned mode) {
  struct block b={0},saved;
  init(&b,n,m,padding,edge);
  memcpy(&saved,&b,sizeof(b));
  double ref[34], y[34];
  for (int i=0;i<34;++i) ref[i]=0x1.456p+23;
  memcpy(ref+1,b.y,n*sizeof(double));
  reset_fp(mode);
  reference(&b,ref+1);
  unsigned expected=flags();
  for (const char *r="PABCD";*r;++r) {
    memcpy(y,ref,sizeof(y));
    memcpy(y+1,b.y,n*sizeof(double));
    reset_fp(mode);
    execute(*r,&b,y+1);
    unsigned actual=flags();
    if (expected!=actual || memcmp(ref,y,sizeof(y)) || memcmp(&b,&saved,sizeof(b))) {
      if (errors++<5)
        printf("mismatch %c n=%d m=%d padding=%d edge=%d frm=%u flags=%u/%u\n",
               *r,n,m,padding,edge,mode,expected,actual);
    }
  }
  ++checked;
}
static int verify(unsigned bits) {
  for (unsigned mode=0;mode<5;++mode) {
    for (int n=2;n<=32;++n) {
      for (int m=1;m<=80 && n*m<=2048;++m)
        for (int padding=0;padding<=3;padding+=3) one_case(n,m,padding,0,mode);
      for (int edge=1;edge<=8;++edge) {
        const int widths[]={1,8,63,64,65,79,80};
        for (size_t j=0;j<COUNT(widths);++j) one_case(n,widths[j],1,edge,mode);
      }
    }
  }
  reset_fp(0);
  const size_t bad[][4]={{0,1,1,1},{1,7,1,1},{33,4,33,33},{3,0,3,3},
                        {3,81,3,3},{3,8,2,3},{3,8,3,2},{3,8,SIZE_MAX,3},{3,8,3,SIZE_MAX},
                        {32,65,32,32},{26,79,26,26},{SIZE_MAX,1,SIZE_MAX,SIZE_MAX},
                        {2,SIZE_MAX,2,2}};
  for (size_t j=0;j<4;++j) {
    for (size_t k=0;k<COUNT(bad);++k) {
      double y[12]={0},old[12]={0};
      if (candidates[j](bad[k][0],bad[k][1],NULL,bad[k][2],NULL,bad[k][3],NULL,y)
          || memcmp(y,old,sizeof(y)) || flags()) ++errors;
      ++declined;
    }
  }
  printf("JSON {\"vlen\":%u,\"cases\":%u,\"arms\":5,\"invalid_controls\":%u,\"errors\":%u}\n",
         bits,checked,declined,errors);
  return errors!=0;
}

static uint64_t now(void) {
  struct timespec t;
  if (clock_gettime(CLOCK_MONOTONIC,&t)) abort();
  return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static int replay(char role) {
  static struct block blocks[COUNT(shapes)];
  unsigned count=0;
  for (size_t k=0;k<COUNT(shapes);++k) {
    init(&blocks[k],shapes[k].n,shapes[k].m,0,0);
    count+=shapes[k].calls;
  }
  double (*work)[32]=calloc(count,sizeof *work);
  if (!work) return 2;
  for (int step=-1;step<3;++step) {
    unsigned i=0,hits=0;
    for (size_t k=0;k<COUNT(shapes);++k)
      for (int j=0;j<shapes[k].calls;++j)
        memcpy(work[i++],blocks[k].y,blocks[k].n*sizeof(double));
    i=0;
    uint64_t t=now();
    for (size_t k=0;k<COUNT(shapes);++k)
      for (int j=0;j<shapes[k].calls;++j)
        hits+=execute(role,&blocks[k],work[i++]);
    uint64_t elapsed=now()-t,hash=UINT64_C(14695981039346656037);
    i=0;
    for (size_t k=0;k<COUNT(shapes);++k)
      for (int j=0;j<shapes[k].calls;++j,++i)
        for (int row=0;row<blocks[k].n;++row) {
          uint64_t bits;
          memcpy(&bits,&work[i][row],sizeof(bits));
          hash=(hash^bits)*UINT64_C(1099511628211);
        }
    printf("JSON {\"role\":\"%c\",\"round\":%d,\"calls\":%u,\"hits\":%u,\"ns\":%"PRIu64",\"hash\":\"%016"PRIx64"\"}\n",
           role,step,count,hits,elapsed,hash);
  }
  free(work);
  return 0;
}

int main(int argc,char **argv) {
  if (argc!=8) return 2;
  unsigned long vlenb;
  __asm__ volatile("csrr %0,vlenb":"=r"(vlenb));
  if (8*vlenb!=strtoul(argv[1],NULL,10)) return 2;
  void *blas=dlopen(argv[2],RTLD_NOW|RTLD_LOCAL);
  if (!blas) { fprintf(stderr,"%s\n",dlerror()); return 2; }
  gemv=resolve(blas,"dgemv_"); trsv=resolve(blas,"dtrsv_");
  for (int i=0;i<4;++i) {
    void *lib=dlopen(argv[3+i],RTLD_NOW|RTLD_LOCAL);
    if (!lib) { fprintf(stderr,"%s\n",dlerror()); return 2; }
    candidates[i]=resolve(lib,"rectangle_then_solve");
    for (int j=0;j<i;++j) if (candidates[i]==candidates[j]) abort();
  }
  if (!strcmp(argv[7],"check")) return verify(8*vlenb);
  if (strlen(argv[7])!=1 || !strchr("ABCD",argv[7][0])) return 2;
  return replay(argv[7][0]);
}
