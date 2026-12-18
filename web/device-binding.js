const escapeHtml=value=>String(value??'').replace(/[&<>"']/g,char=>({
  '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'
}[char]));

const roleLabels={admin:'管理员',reviewer:'审核员',viewer:'只读成员'};

export function deviceBindingForm(users=[]){
  const options=users.map(user=>`<option value="${escapeHtml(user.id)}">${escapeHtml(user.name)} · ${escapeHtml(roleLabels[user.role]||user.role)}</option>`).join('');
  const unavailable=users.length===0;
  return `<form id="device-binding-form"><label>本人身份<select name="user_id" required ${unavailable?'disabled':''}>${options||'<option value="">尚未配置可绑定的员工</option>'}</select></label>${unavailable?'<div class="notice">尚未配置可绑定的员工，请先由管理员在服务器中创建并启用员工账号。</div>':''}<div class="error-text" role="alert"></div><button type="submit" class="primary" ${unavailable?'disabled':''}>绑定这台电脑并进入</button></form>`;
}

export function deviceBindingPayload(userId){
  return {user_id:String(userId||'')};
}
