package bo.ia.chatgo.nexo.agent;

import java.io.*;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;

/** Laboratory transport with narrow client and visit writes. No legacy API or fallback. */
final class CoreV2Api {
    static final String BASE="https://app.chatgo.ia.bo";
    static final String PREFIX="/api/v2/";
    static final Set<String> KINDS=Collections.unmodifiableSet(new HashSet<>(
        Arrays.asList("clients","properties","visits","events","operations")));
    private static final int LIMIT=25,MAX_RESPONSE=2*1024*1024;
    private String cookie="",actor="",workspace="";
    static final class Failure extends IOException {
        final int status;
        Failure(int status,String message){super(message);this.status=status;}
    }
    void clear(){cookie="";actor="";workspace="";}
    JSONObject login(String username,String password)throws Exception{
        clear();
        JSONObject body=new JSONObject().put("username",username).put("password",password);
        try{
            JSONObject result=request("POST","auth/agent-login",body);
            JSONObject user=result.getJSONObject("user");
            if(cookie.isEmpty()||!"advisor".equals(user.optString("role"))||
               !"agency".equals(user.optString("workspaceKind"))||
               !validId(user.optString("id"))||!validId(user.optString("workspaceId")))
                throw new IOException("Identidad inválida");
            actor=user.getString("id");workspace=user.getString("workspaceId");
            verify();
            return user;
        }catch(Exception e){clear();throw e;}
    }
    void verify()throws Exception{
        JSONObject user=request("GET","auth/agent-me",null).getJSONObject("user");
        if(!actor.equals(user.optString("id"))||!workspace.equals(user.optString("workspaceId"))||
           !"advisor".equals(user.optString("role"))||!"agency".equals(user.optString("workspaceKind"))){
            clear();throw new Failure(401,"Sesión no válida.");
        }
    }
    void logout()throws Exception{
        try{if(!cookie.isEmpty())request("POST","auth/agent-logout",new JSONObject());}
        finally{clear();}
    }
    static boolean validId(String v){return v!=null&&v.matches("[A-Za-z0-9_-]{1,128}");}
    JSONObject page(String kind,String after)throws Exception{
        if(!KINDS.contains(kind)||after==null||(!after.isEmpty()&&!validId(after))||
           actor.isEmpty()||workspace.isEmpty())throw new IOException("Consulta inválida");
        verify();
        JSONObject result=request("GET","crm/"+kind+"?limit="+LIMIT+(after.isEmpty()?"":"&after="+after),null);
        JSONArray items=result.getJSONArray("items");
        if(result.getInt("limit")!=LIMIT||items.length()>LIMIT)throw new IOException("Página inválida");
        String last=after;
        for(int i=0;i<items.length();i++){
            JSONObject row=items.getJSONObject(i);String id=row.optString("id");
            if(!validId(id)||id.compareTo(last)<=0||!workspace.equals(row.optString("workspaceId")))
                throw new IOException("Cartera inválida");
            if(kind.equals("properties")){
                JSONArray advisors=row.optJSONArray("advisorIds");boolean permitted=false;
                if(advisors!=null)for(int n=0;n<advisors.length();n++)if(actor.equals(advisors.optString(n)))permitted=true;
                if(!permitted)throw new IOException("Inmueble no autorizado");
            }else if(!actor.equals(row.optString("advisorId")))throw new IOException("Expediente no autorizado");
            last=id;
        }
        if(!result.has("nextCursor"))throw new IOException("Cursor ausente");
        if(!result.isNull("nextCursor")&&(items.length()!=LIMIT||!last.equals(result.optString("nextCursor"))))
            throw new IOException("Cursor inválido");
        return result;
    }
    private JSONObject checkedClient(JSONObject response,String expected)throws Exception{
        JSONObject item=response.getJSONObject("item");
        String id=item.optString("id");
        if(!validId(id)||(!expected.isEmpty()&&!expected.equals(id))||
           !workspace.equals(item.optString("workspaceId"))||!actor.equals(item.optString("advisorId"))||
           response.getLong("revision")<1)throw new IOException("Expediente inválido");
        return response;
    }
    JSONObject client(String id)throws Exception{
        if(!validId(id))throw new IOException("Identificador inválido");
        verify();
        return checkedClient(request("GET","crm/clients/"+id,null),id);
    }
    JSONObject createClient(JSONObject payload,String key)throws Exception{
        if(key==null||!key.matches("[A-Za-z0-9_-]{16,128}"))throw new IOException("Solicitud inválida");
        verify();
        return checkedClient(request("POST","crm/clients",payload,key),"");
    }
    JSONObject editClient(String id,long revision,JSONObject patch)throws Exception{
        if(!validId(id)||revision<1)throw new IOException("Revisión inválida");
        verify();
        return checkedClient(request("PATCH","crm/clients/"+id,new JSONObject().put("revision",revision).put("patch",patch)),id);
    }
    JSONObject visit(String id)throws Exception{
        if(!validId(id))throw new IOException("Identificador inválido");
        verify();
        return checkedClient(request("GET","crm/visits/"+id,null),id);
    }
    JSONObject createVisit(JSONObject payload,String key)throws Exception{
        if(key==null||!key.matches("[A-Za-z0-9_-]{16,128}"))throw new IOException("Solicitud inválida");
        verify();
        JSONObject result=checkedClient(request("POST","crm/visits",payload,key),"");
        JSONObject item=result.getJSONObject("item");
        if(!payload.getString("clientId").equals(item.optString("clientId"))||
           !payload.getString("propertyId").equals(item.optString("propertyId")))throw new IOException("Vínculos inválidos");
        return result;
    }
    JSONObject editVisit(String id,long revision,JSONObject patch)throws Exception{
        if(!validId(id)||revision<1)throw new IOException("Revisión inválida");
        verify();
        return checkedClient(request("PATCH","crm/visits/"+id,new JSONObject().put("revision",revision).put("patch",patch)),id);
    }
    private void commercialKind(String kind)throws IOException{
        if(!"events".equals(kind)&&!"operations".equals(kind))throw new IOException("Tipo inválido");
    }
    JSONObject commercial(String kind,String id)throws Exception{
        commercialKind(kind);if(!validId(id))throw new IOException("Identificador inválido");
        verify();return checkedClient(request("GET","crm/"+kind+"/"+id,null),id);
    }
    JSONObject createCommercial(String kind,JSONObject payload,String key)throws Exception{
        commercialKind(kind);
        if(key==null||!key.matches("[A-Za-z0-9_-]{16,128}"))throw new IOException("Solicitud inválida");
        verify();JSONObject result=checkedClient(request("POST","crm/"+kind,payload,key),"");
        JSONObject item=result.getJSONObject("item");
        for(String field:new String[]{"clientId","propertyId"})
            if(!payload.optString(field,"").equals(item.isNull(field)?"":item.optString(field,"")))
                throw new IOException("Vínculos inválidos");
        return result;
    }
    JSONObject editCommercial(String kind,String id,long revision,JSONObject patch)throws Exception{
        commercialKind(kind);if(!validId(id)||revision<1)throw new IOException("Revisión inválida");
        verify();return checkedClient(request("PATCH","crm/"+kind+"/"+id,new JSONObject().put("revision",revision).put("patch",patch)),id);
    }
    private JSONObject request(String method,String path,JSONObject body)throws Exception{
        return request(method,path,body,null);
    }
    private JSONObject request(String method,String path,JSONObject body,String key)throws Exception{
        HttpsURLConnection c=(HttpsURLConnection)new URL(BASE+PREFIX+path).openConnection();
        c.setInstanceFollowRedirects(false);c.setConnectTimeout(10000);c.setReadTimeout(15000);
        c.setRequestMethod(method);c.setRequestProperty("Accept","application/json");
        c.setRequestProperty("Cache-Control","no-store");c.setUseCaches(false);
        if(key!=null)c.setRequestProperty("Idempotency-Key",key);
        if(!cookie.isEmpty())c.setRequestProperty("Cookie",cookie);
        try{
            if(body!=null){
                byte[] bytes=body.toString().getBytes(StandardCharsets.UTF_8);
                c.setDoOutput(true);c.setRequestProperty("Content-Type","application/json");c.setFixedLengthStreamingMode(bytes.length);
                try(OutputStream out=c.getOutputStream()){out.write(bytes);}
            }
            int code=c.getResponseCode();
            if(code==401){clear();throw new Failure(401,"Usuario, contraseña o sesión no válidos.");}
            if(code==429)throw new Failure(429,"Demasiadas solicitudes. Intentá más tarde.");
            if(code==409)throw new Failure(409,"El expediente cambió o la solicitud ya fue utilizada. Revisá antes de continuar.");
            if(code==404)throw new Failure(404,"Expediente no disponible o acceso retirado.");
            if(code==400)throw new Failure(400,"Revisá los datos del expediente.");
            if(code<200||code>=300)throw new Failure(code,"Core v2 no está disponible para esta solicitud.");
            String type=c.getContentType();
            if(type==null||!"application/json".equalsIgnoreCase(type.split(";",2)[0].trim()))throw new IOException("Respuesta inválida");
            ByteArrayOutputStream out=new ByteArrayOutputStream();
            try(InputStream in=c.getInputStream()){
                byte[] buffer=new byte[8192];int n;
                while((n=in.read(buffer))!=-1){
                    if(out.size()+n>MAX_RESPONSE)throw new IOException("Respuesta demasiado grande");
                    out.write(buffer,0,n);
                }
            }
            JSONObject result=new JSONObject(out.toString("UTF-8"));
            if(path.equals("auth/agent-login")){
                String issued="";
                for(Map.Entry<String,List<String>> h:c.getHeaderFields().entrySet()){
                    if(!"Set-Cookie".equalsIgnoreCase(h.getKey()))continue;
                    for(String value:h.getValue()){
                        String pair=value.split(";",2)[0];
                        if(pair.matches("nexo_session=[A-Za-z0-9_-]{32,128}")){
                            if(!issued.isEmpty())throw new IOException("Sesión duplicada");
                            issued=pair;
                        }
                    }
                }
                cookie=issued;
            }
            return result;
        }finally{c.disconnect();}
    }
}
