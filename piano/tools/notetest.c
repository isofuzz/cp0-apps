#include "../src/piano.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static Piano P;
int main(int argc,char**argv){
    piano_init(&P,"assets"); P.reverb=0.f; P.sustain=0;
    int notes[]={36,43,48,55,60,64,67,72,76,84}; int nn=10;
    double seg=1.2; int frames=(int)(seg*SR);
    float*lr=calloc(frames*2,sizeof*lr);
    FILE*f=fopen(argv[1],"wb");
    uint32_t data=(uint32_t)(frames*nn)*2*2,riff=36+data;
    uint8_t h[44]={'R','I','F','F',0,0,0,0,'W','A','V','E','f','m','t',' ',16,0,0,0,1,0,2,0,
      SR&255,(SR>>8)&255,(SR>>16)&255,0,(SR*4)&255,((SR*4)>>8)&255,((SR*4)>>16)&255,0,4,0,16,0,'d','a','t','a'};
    for(int i=0;i<4;i++){h[4+i]=(riff>>(8*i))&255;h[40+i]=(data>>(8*i))&255;}
    fwrite(h,1,44,f);
    for(int k=0;k<nn;k++){
        memset(lr,0,frames*2*sizeof*lr);
        piano_note(&P,notes[k],1,100);
        for(int off=0;off<frames;off+=480){int n=off+480<=frames?480:frames-off;piano_audio(&P,NULL,lr+off*2,n);}
        piano_note(&P,notes[k],0,100);
        for(int i=0;i<frames*2;i++){float v=lr[i]*32767.f;int16_t s=v>32767?32767:v<-32768?-32768:(int16_t)v;fwrite(&s,2,1,f);}
    }
    fclose(f);
    fprintf(stderr,"notes:"); for(int k=0;k<nn;k++)fprintf(stderr," %d",notes[k]); fprintf(stderr,"\n");
    return 0;
}
