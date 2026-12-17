module delay_line (
    input  wire       clk,
    input  wire       rst,
    input  wire [7:0] din,
    output reg  [7:0] dout
);
    reg [7:0] stage1;
    reg [7:0] stage2;

    always @(posedge clk) begin
        if (rst) begin
            stage1 <= 8'd0;
            stage2 <= 8'd0;
            dout   <= 8'd0;
        end else begin
            stage1 <= din;
            stage2 <= stage1;
            dout   <= stage2;
        end
    end
endmodule
