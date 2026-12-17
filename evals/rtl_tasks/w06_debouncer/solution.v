module debouncer #(
    parameter STABLE = 4
) (
    input  wire clk,
    input  wire rst,
    input  wire din,
    output reg  dout
);
    reg [7:0] count;

    always @(posedge clk) begin
        if (rst) begin
            dout  <= 1'b0;
            count <= 8'd0;
        end else if (din == dout) begin
            count <= 8'd0;
        end else if (count == STABLE - 1) begin
            dout  <= din;
            count <= 8'd0;
        end else begin
            count <= count + 8'd1;
        end
    end
endmodule
