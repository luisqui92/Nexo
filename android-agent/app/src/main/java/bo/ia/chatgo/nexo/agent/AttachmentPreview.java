package bo.ia.chatgo.nexo.agent;

import android.app.Activity;
import android.app.Dialog;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.pdf.PdfRenderer;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;
import android.view.Gravity;
import android.view.Window;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.io.*;
import java.net.URL;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;

final class AttachmentPreview {
    private static final int LIMIT=10*1024*1024, EDGE=1600;
    private final Activity activity;
    private final String url,mime,name;
    private String cookie;
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private final Handler ui=new Handler(Looper.getMainLooper());
    private volatile boolean closed;
    private File temp;
    private Dialog dialog;
    private ImageView image;
    private TextView message;
    private Button previous,next;
    private int page,count;
    private boolean loading;
    private Bitmap displayed;
    AttachmentPreview(Activity activity,String url,String cookie,String mime,String name){
        this.activity=activity;this.url=url;this.cookie=cookie;this.mime=mime;this.name=name;
    }
    static void cleanAbandoned(File cache){
        File[] files=cache.listFiles(f->f.isFile()&&f.getName().startsWith("nexo-preview-"));
        if(files!=null)for(File f:files)f.delete();
    }
    private int dp(int n){return (int)(activity.getResources().getDisplayMetrics().density*n+.5f);}
    void show(){
        dialog=new Dialog(activity);
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
        LinearLayout root=new LinearLayout(activity);root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(16),dp(16),dp(16),dp(12));root.setBackgroundColor(Color.WHITE);
        TextView title=new TextView(activity);title.setText(name);title.setTextColor(0xff164d45);title.setTextSize(18);title.setMaxLines(2);
        root.addView(title);
        message=new TextView(activity);message.setTextColor(0xff52645e);message.setPadding(0,dp(8),0,dp(8));message.setText("Abriendo archivo privado…");root.addView(message);
        image=new ImageView(activity);image.setScaleType(ImageView.ScaleType.FIT_CENTER);image.setContentDescription("Vista del documento");
        root.addView(image,new LinearLayout.LayoutParams(-1,0,1));
        LinearLayout controls=new LinearLayout(activity);controls.setGravity(Gravity.CENTER);
        previous=new Button(activity);previous.setText("Anterior");previous.setAllCaps(false);previous.setEnabled(false);
        next=new Button(activity);next.setText("Siguiente");next.setAllCaps(false);next.setEnabled(false);
        Button exit=new Button(activity);exit.setText("Cerrar");exit.setAllCaps(false);exit.setOnClickListener(v->close());
        previous.setOnClickListener(v->render(page-1,false));next.setOnClickListener(v->render(page+1,false));
        controls.addView(previous,new LinearLayout.LayoutParams(0,-2,1));controls.addView(next,new LinearLayout.LayoutParams(0,-2,1));
        controls.addView(exit,new LinearLayout.LayoutParams(0,-2,1));root.addView(controls);
        dialog.setContentView(root);dialog.setOnDismissListener(d->dispose());
        Window w=dialog.getWindow();if(w!=null)w.addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        dialog.show();if(w!=null)w.setLayout(-1,-1);
        render(0,true);
    }
    private void download() throws IOException {
        HttpsURLConnection c=(HttpsURLConnection)new URL(url).openConnection();
        c.setInstanceFollowRedirects(false);c.setConnectTimeout(10000);c.setReadTimeout(15000);
        c.setRequestProperty("Cookie",cookie);c.setRequestProperty("Accept",mime);
        c.setRequestProperty("Accept-Encoding","identity");
        try{
            if(c.getResponseCode()!=200)throw new IOException("Archivo no disponible.");
            String type=c.getContentType();
            if(type==null||!mime.equals(type.split(";",2)[0]))throw new IOException("Formato inesperado.");
            long expected=c.getContentLengthLong();
            if(expected<=0||expected>LIMIT)throw new IOException("Archivo fuera del límite.");
            temp=File.createTempFile("nexo-preview-",".bin",activity.getCacheDir());
            long size=0;
            try(InputStream in=c.getInputStream();OutputStream out=new FileOutputStream(temp)){
                byte[] buffer=new byte[16384];int n;
                while((n=in.read(buffer))!=-1){
                    if(closed)throw new IOException("Vista cerrada.");
                    size+=n;if(size>expected||size>LIMIT)throw new IOException("Archivo fuera del límite.");
                    out.write(buffer,0,n);
                }
            }
            if(size!=expected)throw new IOException("Descarga incompleta.");
        }finally{c.disconnect();cookie="";}
    }
    private void render(int requested,boolean first){
        if(closed||loading||requested<0||(!first&&requested>=count))return;
        loading=true;previous.setEnabled(false);next.setEnabled(false);
        message.setText(first?"Abriendo archivo privado…":"Abriendo página…");
        worker.execute(()->{
            Bitmap result=null;
            try{
                if(first)download();
                if(closed)return;
                int pages=1;
                if("application/pdf".equals(mime)){
                    ParcelFileDescriptor fd=ParcelFileDescriptor.open(temp,ParcelFileDescriptor.MODE_READ_ONLY);
                    PdfRenderer renderer;
                    try{renderer=new PdfRenderer(fd);}catch(Exception e){fd.close();throw e;}
                    try(PdfRenderer pdf=renderer){
                        pages=pdf.getPageCount();
                        if(pages<1||requested>=pages)throw new IOException("Documento sin páginas.");
                        try(PdfRenderer.Page p=pdf.openPage(requested)){
                            double scale=Math.min((double)EDGE/p.getWidth(),(double)EDGE/p.getHeight());
                            int width=Math.max(1,(int)(p.getWidth()*scale)),height=Math.max(1,(int)(p.getHeight()*scale));
                            result=Bitmap.createBitmap(width,height,Bitmap.Config.ARGB_8888);
                            result.eraseColor(Color.WHITE);
                            p.render(result,null,null,PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY);
                        }
                    }
                }else{
                    BitmapFactory.Options opt=new BitmapFactory.Options();opt.inJustDecodeBounds=true;
                    BitmapFactory.decodeFile(temp.getAbsolutePath(),opt);
                    if(opt.outWidth<=0||opt.outHeight<=0||opt.outWidth>24000||opt.outHeight>24000)
                        throw new IOException("Imagen incompatible.");
                    opt.inJustDecodeBounds=false;opt.inSampleSize=1;
                    while(Math.max(opt.outWidth,opt.outHeight)/opt.inSampleSize>EDGE)opt.inSampleSize*=2;
                    result=BitmapFactory.decodeFile(temp.getAbsolutePath(),opt);
                    if(result==null)throw new IOException("Imagen incompatible.");
                }
                Bitmap ready=result;int total=pages;result=null;
                ui.post(()->{
                    if(closed){ready.recycle();return;}
                    image.setImageBitmap(null);if(displayed!=null)displayed.recycle();
                    displayed=ready;image.setImageBitmap(ready);page=requested;count=total;loading=false;
                    message.setText("application/pdf".equals(mime)?"Página "+(page+1)+" de "+count:"Fotografía");
                    previous.setEnabled(page>0);next.setEnabled(page+1<count);
                });
            }catch(Exception|OutOfMemoryError e){
                if(result!=null)result.recycle();
                ui.post(()->{if(!closed){loading=false;message.setText("No se pudo visualizar el archivo. Cerrá e intentá de nuevo.");}});
            }
        });
    }
    void close(){
        if(dialog!=null&&dialog.isShowing())dialog.dismiss();else dispose();
    }
    private void dispose(){
        if(closed)return;closed=true;
        if(image!=null)image.setImageBitmap(null);
        if(displayed!=null){displayed.recycle();displayed=null;}
        worker.execute(()->{if(temp!=null)temp.delete();cookie="";});
        worker.shutdown();
    }
}
